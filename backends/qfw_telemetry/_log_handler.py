"""
The logs tier's handler: Python logging records out as OpenTelemetry logs.

The SDK used to carry this handler as opentelemetry.sdk._logs.LoggingHandler.
It deprecated it in favour of the handler in opentelemetry-instrumentation-
logging and removed it in 1.46.0. That package is a beta that pins
opentelemetry-semantic-conventions to its own release, and through it
opentelemetry-api to a single OpenTelemetry release, so taking it on would
hold QFw to whichever release it was built for. The translation is small,
and the keyword form of the logs API's Logger.emit is the same from 1.44,
QFw's floor, through 1.46, so QFw keeps its own handler instead.

It writes what the SDK's handler wrote, so the records a collector receives
do not change with the SDK release: the message as the body, the level as
the severity, the context current when the line was written (which is what
stitches a line to its span), the code location, the exception when there
is one, and any extra attributes the call site attached.

Importing this module needs the OpenTelemetry API, and the handler needs an
SDK LoggerProvider, so import it only once the logs tier is on.
"""

import contextvars
import logging
import threading
import time
import traceback
from collections.abc import Mapping, Sequence

from opentelemetry.context import get_current

try:  # 1.46 and later: the logs API is stable
	from opentelemetry.logs import SeverityNumber
except ImportError:  # 1.44 and 1.45
	from opentelemetry._logs import SeverityNumber

# The attributes every logging.LogRecord has. Anything else on a record came
# from the call site, through extra=, and goes out as an attribute.
_RECORD_FIELDS = frozenset((
	"args", "asctime", "created", "exc_info", "exc_text", "filename",
	"funcName", "getMessage", "levelname", "levelno", "lineno", "message",
	"module", "msecs", "msg", "name", "pathname", "process", "processName",
	"relativeCreated", "stack_info", "taskName", "thread", "threadName"))

# OpenTelemetry's names for the two Python levels it names differently.
_SEVERITY_TEXT = {"WARNING": "WARN", "CRITICAL": "FATAL"}

# Values a log record's body can hold as they are.
_BODY_TYPES = (type(None), bool, bytes, int, float, str, Sequence, Mapping)


def severity_number(levelno):
	"""
	The OpenTelemetry severity of a Python level, mapped as the SDK did.

	Each decade of Python levels, 10 for debug to 50 for critical, is one
	OpenTelemetry range of four. The decade's own level is the first of the
	four, the next two levels the second and third, and the rest of the
	decade the fourth. So DEFw's categories, levels 30 to 35, go out as WARN
	to WARN4.
	"""
	if levelno < logging.DEBUG:
		return SeverityNumber.UNSPECIFIED
	if levelno > logging.CRITICAL + 3:
		return SeverityNumber.FATAL4
	return SeverityNumber(4 * (levelno // 10) + 1 + min(levelno % 10, 3))


def _attributes(record):
	attributes = {key: value for key, value in vars(record).items()
		if key not in _RECORD_FIELDS}
	attributes["code.file.path"] = record.pathname
	attributes["code.function.name"] = record.funcName
	attributes["code.line.number"] = record.lineno
	if record.exc_info:
		kind, value, tb = record.exc_info
		if kind is not None:
			attributes["exception.type"] = kind.__name__
		if value is not None and value.args:
			attributes["exception.message"] = str(value.args[0])
		if tb is not None:
			attributes["exception.stacktrace"] = "".join(
				traceback.format_exception(*record.exc_info))
	return attributes


class LogHandler(logging.Handler):
	"""Exports every record it handles through one LoggerProvider."""

	# A record written while this handler is exporting another is dropped,
	# not exported: exporting it could recurse without end. The tier's
	# filter already keeps the exporter's own loggers out; this covers
	# anything else that logs on the way.
	_emitting = contextvars.ContextVar("qfw_log_handler_emitting",
		default=False)

	def __init__(self, logger_provider, level=logging.NOTSET):
		super().__init__(level=level)
		self._logger_provider = logger_provider

	def _body(self, record):
		if self.formatter:
			return self.format(record)
		# A message logged as a value with no arguments, a dict say, goes out
		# as that value when a body can hold it, as the SDK's handler sent
		# it, and as its text when it cannot.
		if not record.args and not isinstance(record.msg, str):
			if isinstance(record.msg, _BODY_TYPES):
				return record.msg
			return str(record.msg)
		return record.getMessage()

	def emit(self, record):
		if self._emitting.get():
			return
		token = self._emitting.set(True)
		try:
			body = self._body(record)
			self._logger_provider.get_logger(record.name).emit(
				timestamp=int(record.created * 1e9),
				observed_timestamp=time.time_ns(),
				context=get_current(),
				severity_number=severity_number(record.levelno),
				severity_text=_SEVERITY_TEXT.get(
					record.levelname, record.levelname),
				body=body,
				attributes=_attributes(record))
		except Exception:
			# A record that cannot be exported must not fail the line that
			# wrote it. handleError reports it the way logging does.
			self.handleError(record)
		finally:
			self._emitting.reset(token)

	def flush(self):
		"""
		Ask the provider to export what it holds, without waiting for it.

		On a thread of its own, as the SDK's handler did: logging holds this
		handler's lock while it flushes, and an export that logs would wait
		on that lock (opentelemetry-python#4636). No thread can start once
		the interpreter is shutting down, and by then the provider's own
		exit hook flushes it anyway.
		"""
		try:
			threading.Thread(
				target=self._logger_provider.force_flush, daemon=True).start()
		except RuntimeError:
			pass
