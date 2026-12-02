/* Asynchronous UI lifetime: navigation and course epochs also reject A -> B -> A. */
window.RequestScope = (() => {
  let courseEpoch = 0, routeEpoch = 0;
  const reads = new Map();
  const listeners = new Set();
  const notify = () => { [...listeners].forEach(callback => callback()); };
  const identity = () => {
    let session = null;
    try { session = JSON.parse(localStorage.getItem('ca_session') || 'null'); } catch (_) {}
    return [API.config.token, session?.token, session?.loginStartedAt, session?.user?.userId].join('|');
  };
  function capture(view) {
    const login = identity(), course = API.config.activeCourseId;
    const ce = courseEpoch, re = routeEpoch;
    return () => login === identity() && course === API.config.activeCourseId && ce === courseEpoch &&
      (!view || (Router.current === view && re === routeEpoch));
  }
  function guard(view, callback) {
    const current = capture(view);
    return function (...args) {
      if (!current()) return;
      const result = callback.apply(this, args);
      if (result && typeof result.catch === 'function') {
        return result.catch(error => { if (current()) throw error; });
      }
      return result;
    };
  }
  async function wait(value, current) {
    const result = await value;
    if (!current()) throw new DOMException('页面上下文已变化', 'AbortError');
    return result;
  }
  function begin(channel) {
    const next = (reads.get(channel) || 0) + 1;
    reads.set(channel, next);
    const current = capture(Router.current);
    return () => current() && reads.get(channel) === next;
  }
  return { capture, begin, guard, wait,
    subscribe(callback) { listeners.add(callback); return () => listeners.delete(callback); },
    courseChanged() { ++courseEpoch; notify(); },
    navigated() { ++routeEpoch; notify(); }
  };
})();
