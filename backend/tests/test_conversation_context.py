import json
from unittest.mock import patch

from test_p0_practice_integrity import PracticeFixture
from app.agent_st.agent.store import AgentStore
from app.agent_st.agent.context import ToolContext
from app.agent_st.agent.conversation_context import observe, metadata, read_context, prompt, MAX_BYTES
from app.models.ai import ChatMessage
from app.config import settings


class ConversationContextTests(PracticeFixture):
    def setUp(self):
        super().setUp()
        self.persistence = patch('app.agent_st.persistence.SessionLocal', self.sessions)
        self.persistence.start()
        self.flag = patch.object(settings, 'AGENT_CONVERSATION_CONTEXT_ENABLED', True)
        self.flag.start()
        self.store = AgentStore('STU', 'CA')
        self.sid = self.store.ensure_session(None, 'explain')

    def tearDown(self):
        self.flag.stop()
        self.persistence.stop()
        super().tearDown()

    def record(self, role='student', tool='my_alerts', result=None, args=None, stopped=False):
        ctx = ToolContext(store=self.store, flow_id='explain', user_id='STU', extra={'role': role})
        observe(ctx, tool, args or {}, result if result is not None else {'items': [{'kpId': 'KP1', 'kpName': 'First'}]})
        ctx.turn['conversation_stopped'] = stopped
        mid = self.store.add_message(self.sid, 'assistant', 'answer')
        meta = metadata(ctx, self.sid, mid)
        self.store.set_last_tool_log(self.sid, [meta] if meta else [], message_id=mid)
        return mid

    def test_three_roles_six_reference_shapes(self):
        for role, tool, field in [('student', 'my_alerts', 'kpId'), ('teacher', 'class_alerts', 'studentId'), ('admin', 'course_overview', 'courseId')]:
            for case in range(6):
                with self.subTest(role=role, case=case):
                    result = {'items': [{field: 'ONE', 'name': 'One'}, {}, {field: 'THREE', 'name': 'Three'}]}
                    if case == 1: result = {'items': [{field: str(i)} for i in range(12)]}
                    if case == 2: result = {field: 'CORRECTED', 'name': 'New focus'}
                    if case == 3: result = {'items': []}
                    if case == 4: result = {'profile': {field: 'ONE'}}
                    if case == 5: result['password'] = 'NEVER_COPY'
                    self.record(role, tool, result, {'days': 3, 'api_key': 'NEVER_COPY'})
                    history = read_context(self.store, self.sid, role)
                    self.assertTrue(history)
                    obs = history[-1]['observations'][-1]
                    self.assertEqual(obs['parameters'], {'days': 3})
                    self.assertNotIn('NEVER_COPY', json.dumps(history))
                    if case == 0: self.assertEqual(obs['groups']['result.items']['items'][1], {})
                    if case == 1: self.assertTrue(obs['groups']['result.items']['truncated'])
                    if case == 2: self.assertEqual(obs['groups']['result']['items'][0][field], 'CORRECTED')
                    if case == 3: self.assertEqual(obs['groups'], {})

    def test_scope_and_role_isolation(self):
        self.record()
        self.assertEqual(read_context(AgentStore('OTHER', 'CA'), self.sid, 'student'), [])
        self.assertEqual(read_context(AgentStore('STU', 'CB'), self.sid, 'student'), [])
        self.assertEqual(read_context(self.store, self.sid, 'teacher'), [])
        self.assertEqual(read_context(self.store, 'other-session', 'student'), [])

    def test_failed_pending_and_stopped_tools_leave_no_context(self):
        for result in [{'error': 'failed'}, {'pending': True}, {'needsChoice': True}]:
            self.record(result=result)
        self.record(stopped=True)
        self.record(tool='delete_course', result={'courseId': 'CA'})
        self.assertEqual(read_context(self.store, self.sid, 'student'), [])

    def test_exact_message_write_even_after_later_reply(self):
        first = self.store.add_message(self.sid, 'assistant', 'first')
        second = self.store.add_message(self.sid, 'assistant', 'second')
        log = [{'kind': 'action', 'action_id': 'A', 'status': 'pending'}]
        self.store.set_last_tool_log(self.sid, log, message_id=first)
        with self.sessions() as db:
            self.assertEqual(json.loads(db.get(ChatMessage, first).tool_log), log)
            self.assertEqual(json.loads(db.get(ChatMessage, second).tool_log), [])
        AgentStore('OTHER', 'CA').set_last_tool_log(self.sid, [], message_id=first)
        with self.sessions() as db: self.assertEqual(json.loads(db.get(ChatMessage, first).tool_log), log)

    def test_bad_metadata_and_off_switch_fall_back(self):
        mid = self.record()
        with patch.object(settings, 'AGENT_CONVERSATION_CONTEXT_ENABLED', False):
            self.assertEqual(prompt(self.store, self.sid, 'student'), '')
        with self.sessions() as db:
            row = db.get(ChatMessage, mid)
            data = json.loads(row.tool_log)
            data[0]['version'] = 999
            row.tool_log = json.dumps(data); db.commit()
        self.assertEqual(read_context(self.store, self.sid, 'student'), [])

    def test_budget_and_no_invented_legacy_objects(self):
        self.store.add_message(self.sid, 'assistant', 'Earlier I said KP999, but no verified tools')
        self.assertEqual(read_context(self.store, self.sid, 'student'), [])
        for _ in range(4):
            self.record(result={'items': [{'kpId': str(i), 'kpName': '长'*900, 'answer': 'SECRET'} for i in range(100)]})
        data = read_context(self.store, self.sid, 'student')
        self.assertLessEqual(len(json.dumps(data, ensure_ascii=False).encode()), MAX_BYTES)
        self.assertNotIn('SECRET', json.dumps(data))

    def test_live_facts_require_refresh_instruction(self):
        self.record(result={'kpId': 'KP1', 'rate': 10, 'password': 'SECRET'})
        text = prompt(self.store, self.sid, 'student')
        self.assertIn('须重新调用', text)
        self.assertNotIn('"rate"', text)
        self.assertIn('不等于点击批准', text)

    def test_skill_and_trial_do_not_receive_other_skill_references(self):
        self.record()
        self.assertEqual(prompt(self.store, self.sid, 'student', ['get_question']), '')
        self.assertEqual(prompt(self.store, self.sid, 'student', trial=True), '')

    def test_trial_store_keeps_logs_in_memory_with_exact_message_api(self):
        from app.services.skill_trial import TrialStore
        trial = TrialStore('STU', 'CA', [])
        mid = trial.add_message(trial.session_id, 'assistant', 'trial answer')
        trial.set_last_tool_log(trial.session_id, [{'kind': 'tool', 'name': 'resolve_topic'}], message_id=mid)
        self.assertEqual(trial.tool_log[0]['name'], 'resolve_topic')
        ctx = ToolContext(store=trial, flow_id='explain', user_id='STU', extra={'role': 'teacher', '_skillTrial': True})
        observe(ctx, 'resolve_topic', {}, {'kp_id': 'KP1'})
        self.assertIsNone(metadata(ctx, trial.session_id, mid))

    def test_real_runner_persists_then_passes_context_to_next_turn(self):
        from app.agent_st.agent import runtime
        from types import SimpleNamespace
        captured = []
        replies = [
            {'content': '', 'tool_calls': [{'id': 'T1', 'name': 'my_alerts', 'arguments': '{}'}]},
            {'content': 'First and second.', 'tool_calls': []},
            {'content': 'The second topic needs fresh evidence.', 'tool_calls': []},
        ]
        def complete(messages, tools, **kw):
            captured.append(messages[0]['content'])
            reply = replies.pop(0)
            if reply['content']: kw['on_text_delta'](reply['content'])
            return reply
        with patch.object(runtime, 'get_settings', return_value=SimpleNamespace(agent_runtime='legacy', max_steps=10, off_topic_score=0.1)), \
             patch.object(runtime, 'ensure_bank_indexed'), \
             patch.object(runtime.llm, 'chat_available', return_value=True), \
             patch.object(runtime.llm, 'complete_stream', side_effect=complete), \
             patch.object(runtime, 'execute', return_value={'items': [{'kpId': 'KP1'}, {'kpId': 'KP2'}]}), \
             patch.object(runtime, 'build_system_prompt', return_value='Synthetic tutor.'), \
             patch('app.agent_st.rag.structure.kp_catalog_text', return_value=''), \
             patch.object(runtime, 'bind_course_identity', side_effect=lambda x, _: x), \
             patch('app.services.learner_portrait.remember_turn'):
            for message in ['List my alerts', 'What about the second?']:
                events = list(runtime.run_turn(message=message, flow_id='explain', session_id=self.sid,
                    context={'role': 'student', 'courseId': 'CA'}, store=self.store, user_id='STU', course_id='CA'))
                self.assertEqual(events[-1]['type'], 'done')
        self.assertNotIn('KP2', captured[0])
        self.assertIn('KP2', captured[-1])
        self.assertTrue(read_context(self.store, self.sid, 'student'))
