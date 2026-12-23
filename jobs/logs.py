"""System log lines, in the form the control window reads: time, a six-letter kind, text."""
import logging

KINDS = {"audit": "AUDIT", "agents": "AGENT", "mailbox": "MAIL"}


class SystemLog(logging.Formatter):
    def __init__(self):
        super().__init__("%(asctime)s  %(kind)-6s %(message)s", "%Y-%m-%d %H:%M:%S")

    def format(self, record):
        record.kind = "ERROR" if record.levelno >= logging.ERROR else "WARN" if record.levelno >= logging.WARNING else KINDS.get(record.name, "SERVER")
        return super().format(record)
