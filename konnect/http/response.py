# Copyright 2023-2026  Dom Sekotill <dom.sekotill@kodo.org.uk>

"""
Response classes for HTTP requests

Instances of the classes contained in this module are not created directly by users, instead
they are returned from `konnect.http.Session` methods.  If needed for typing, they are
exported from `konnect.http`.
"""

from __future__ import annotations

import warnings
from asyncio import IncompleteReadError
from asyncio import LimitOverrunError
from codecs import decode
from http import HTTPStatus
from itertools import chain
from typing import TYPE_CHECKING
from typing import NamedTuple
from urllib.parse import urljoin

from anyio import EndOfStream
from konnect.curl import _docs

if TYPE_CHECKING:
	from collections.abc import AsyncIterator
	from collections.abc import Awaitable
	from collections.abc import Buffer
	from collections.abc import Callable
	from collections.abc import Iterator
	from typing import Final
	from typing import Self

	import anyio.abc

	from .request import Request

REDIRECT_CODES = [
	HTTPStatus.MOVED_PERMANENTLY,
	HTTPStatus.FOUND,
	HTTPStatus.SEE_OTHER,
	HTTPStatus.TEMPORARY_REDIRECT,
	HTTPStatus.PERMANENT_REDIRECT,
]


def _check_non_empty[**P](
	func: Callable[P, Awaitable[bytes]],
) -> Callable[P, Awaitable[bytes]]:
	if not __debug__:
		return func

	async def wrap(*args: P.args, **kwargs: P.kwargs) -> bytes:
		resp = await func(*args, **kwargs)
		assert len(resp) > 0, f"empty bytes response from {func}"
		return resp

	return wrap


def _parse_statusline(statusline: Buffer) -> tuple[str, HTTPStatus, str]:
	match decode(statusline, "ascii").split(maxsplit=2):
		case [version, code, phrase]:
			return (version, HTTPStatus(int(code)), phrase.strip())
		case [version, code]:
			status = HTTPStatus(int(code))
			return (version, status, status.phrase)
		case badline:
			msg = f"not a valid HTTP status line: {badline[:30]}"
			raise ValueError(msg)


def _parse_field(field: bytes) -> tuple[str, dict[str, str]]:
	# Return an item and parameters as a dict
	item, *params = field.decode("utf-8").split(";")
	return item, {
		key.lstrip(): value.rstrip().strip('"')
		for key, _, value in (param.partition("=") for param in params)
	}


class ContentType(NamedTuple):
	"""
	A parsed Content-Type field
	"""

	media_type: str
	charset: str
	boundary: str | None


class ReadStream:
	"""
	A readable stream for response bodies

	This class implements the methods for `asyncio.StreamReader` and
	`anyio.abc.ByteReceiveStream`, allowing it to be passed to library functions that may
	require either of those interfaces, regardless of the actual async runtime used.
	"""

	def __init__(self, stream: anyio.abc.ByteReceiveStream) -> None:
		self._stream = stream
		self._buffer = b""
		self._closed = False

	def __aiter__(self) -> AsyncIterator[bytes]:
		return self._stream.__aiter__()

	def aclose(self) -> Awaitable[None]:
		"""
		Close the stream

		Implements `anyio.abc.AsyncResource.aclose()`
		"""
		self._closed = True
		return self._stream.aclose()

	@_check_non_empty
	async def receive(self, max_bytes: int = 65536, /) -> bytes:
		"""
		Read and return up to `max_bytes` bytes from the stream

		Implements `anyio.abc.ByteReceiveStream.receive()`
		"""
		if self._buffer:
			data, self._buffer = self._buffer, b""
			return data
		try:
			return await self._stream.receive(max_bytes)
		except EndOfStream:
			self._closed = True
			raise

	@warnings.deprecated(
		"Use konnect.curl.compat.AsyncioStreamReader with the return from Response.stream"
	)
	@_docs.deprecated(
		reason="Wrap the result of Response.stream with `konnect.curl.compat.AsyncioStreamReader` to use readuntil()",
		version="0.5.0",
	)
	def readuntil(self, separator: bytes = b"\n") -> Awaitable[bytes]:
		"""
		Read and return up-to and including the first instance of `separator` in the stream

		If an EOF occurs before encountering the separator `IncompleteReadError` is raised.
		If the separator is not encountered within the configured buffer size limit for the
		stream, `LimitOverrunError` is raised and the buffer left intact.

		Implements `asyncio.StreamReader.readuntil()`
		"""
		return self._readuntil(separator)

	async def _readuntil(self, separator: bytes = b"\n") -> bytes:
		chunks = list[bytes]()
		length = 0
		split = -1
		while split < 0:
			try:
				data = await self.receive()
			except EndOfStream:
				raise IncompleteReadError(b"".join(chunks), None)
			if (split := data.find(separator)) >= 0:
				split += len(separator)
				assert len(data) >= split
				data, self._buffer = data[:split], data[split:]
			chunks.append(data)
			length += len(data)
		return b"".join(chunks)

	@warnings.deprecated(
		"Use konnect.curl.asyncio.asyncio_stream_reader with the return from Response.stream",
	)
	@_docs.deprecated(
		reason="Wrap the result of Response.stream with `konnect.curl.asyncio.asyncio_stream_reader` to use read()",
		version="0.5.0",
	)
	async def read(self, max_size: int = -1, /) -> bytes:
		"""
		Read and return up to `max_size` bytes from the stream

		Be cautious about calling this with a non-positive `max_size` as the entire stream
		will be stored in memory.

		Implements `asyncio.StreamReader.read()`
		"""
		# shortcut `read(0)` as apparently some libraries use it to check return type
		if max_size == 0:
			return b""
		if max_size > 0:
			try:
				return await self.receive(max_size)
			except EndOfStream:
				return b""
		# Collect ALL THE DATA and return it
		self._closed = True
		return b"".join([chunk async for chunk in self._stream])

	@warnings.deprecated(
		"Use konnect.curl.asyncio.asyncio_stream_reader with the return from Response.stream",
	)
	@_docs.deprecated(
		reason="Wrap the result of Response.stream with `konnect.curl.asyncio.asyncio_stream_reader` to use readline()",
		version="0.5.0",
	)
	async def readline(self) -> bytes:
		r"""
		Read and return one '\n' terminated line from the stream

		Unlike `readuntil()` an incomplete line will be returned of an EOF occurs, and
		`ValueError` is raised instead of `LimitOverrunError`.  In the event of
		a `LimitOverrunError` the buffer is also cleared.

		This implementation differs very slightly from Asyncio's, as the behaviour described
		there is a hot mess.  It is *highly* recommended you use `readuntil` instead.

		Implements `asyncio.StreamReader.readline()`
		"""
		try:
			return await self._readuntil(b"\n")
		except IncompleteReadError as exc:
			return exc.partial
		except LimitOverrunError as exc:
			self._buffer = b""
			raise ValueError(exc.args[0])

	@warnings.deprecated(
		"Use konnect.curl.asyncio.asyncio_stream_reader with the return from Response.stream",
	)
	@_docs.deprecated(
		reason="Wrap the result of Response.stream with `konnect.curl.asyncio.asyncio_stream_reader` to use readexactly()",
		version="0.5.0",
	)
	async def readexactly(self, size: int, /) -> bytes:
		"""
		Read and return exactly `size` bytes from the stream

		Implements `asyncio.StreamReader.readexactly()`
		"""
		chunks = list[bytes]()
		try:
			while size > 0:
				chunks.append(chunk := await self.receive(size))
				size -= len(chunk)
			assert size == 0, "ReadStream.receive() returned too many bytes"
		except EndOfStream:
			IncompleteReadError(b"".join(chunks), size)
		return b"".join(chunks)

	@warnings.deprecated(
		"Use konnect.curl.asyncio.asyncio_stream_reader with the return from Response.stream",
	)
	@_docs.deprecated(
		reason="Wrap the result of Response.stream with `konnect.curl.asyncio.asyncio_stream_reader` to use at_eof()",
		version="0.5.0",
	)
	def at_eof(self) -> bool:
		"""
		Return `True` if the buffer is empty and an end-of-file has been indicated
		"""
		return self._closed and not self._buffer


class Response:
	"""
	A class for response details, and header and body accessors
	"""

	def __init__(
		self, statusline: Buffer, request: Request[Self], stream: anyio.abc.ByteReceiveStream
	) -> None:
		version, code, status = _parse_statusline(statusline)

		self.version: Final = version
		self.code: Final = code
		self.status: Final = status
		self.request: Final = request

		# TODO(dom): complete deprecation of ReadStream in version 0.6.0
		# https://code.kodo.org.uk/konnect/konnect.http/-/work_items/21
		self.stream: Final = ReadStream(stream)

		self.headers = list[tuple[str, bytes]]()
		self.trailers = list[tuple[str, bytes]]()
		self.previous: Response | None = None

	def __repr__(self) -> str:
		return f"<Response {self.code} {self.status}>"

	def get_fields(self, name: str) -> Iterator[bytes]:
		"""
		Return the values of each instance of a named header or trailer field
		"""
		name = name.lower()
		for current, value in chain(self.headers, self.trailers):
			assert current.islower()
			if name == current:
				yield value

	def field(self, name: str) -> str:
		"""
		Return all items of the named header or trailer field as a single value

		All values of the field will be returned as a comma-separated list.  Note there is
		no attempt made to check for fields that should not be lists.

		Set-Cookie fields cannot be accessed this way as commas have a different meaning
		within their structure.

		See: https://www.rfc-editor.org/rfc/rfc9110#section-5.3
		"""
		if name.lower() == "set-cookie":
			msg = "Set-Cookie fields cannot be accessed as a single field; use get_fields()"
			raise ValueError(msg)
		return ", ".join(val.decode("utf-8") for val in self.get_fields(name))

	def _each_field(self, name: str) -> Iterator[bytes]:
		# Return a generator yielding each instance of a field, split on commas; may have
		# surrounding spaces
		return (inst.strip() for value in self.get_fields(name) for inst in value.split(b","))

	def content_type(self) -> ContentType:
		"""
		Return a parsed Content-Type field
		"""
		media_type, params = _parse_field(next(self.get_fields("content-type")))
		return ContentType(
			media_type=media_type,
			charset=params.get("charset", "us-ascii").lower(),
			boundary=params.get("boundary"),
		)

	def link(self, rel: str) -> str | None:
		"""
		Return a Link field with the given "rel" attribute, if any
		"""
		for link in self._each_field("link"):
			url, params = _parse_field(link)
			if params.get("rel") == rel:
				return urljoin(self.request.url, url.lstrip("<").rstrip(">"))
		return None

	def get_redirect(self) -> str | None:
		"""
		Return the URL that a redirect response is directed to, or None for non-redirect responses
		"""
		if self.code not in REDIRECT_CODES:
			return None
		for name, value in self.headers:
			assert name.islower()
			if name == "location":
				return urljoin(self.request.url, value.decode("ascii"))
