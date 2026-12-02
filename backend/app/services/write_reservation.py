"""Serialize reference creation and explicit permanent cleanup on SQLite."""


def reserve_write(db):
    if db.new or db.dirty or db.deleted:
        raise RuntimeError("写入预约必须在业务修改之前获取")
    db.rollback()
    connection = db.connection()
    if connection.dialect.name != "sqlite":
        raise RuntimeError("当前事务预约仅配置 SQLite")
    connection.exec_driver_sql("BEGIN IMMEDIATE")
