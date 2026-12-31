Changelog
=========


0.5.0 (2026-12-31)
------------------

### Changed

- Minimum Python version is now 3.13
- Hooks are no longer generic
- The response class passed to `Request` no longer needs to match the 
  `Session.response_class` attribute of the passed session.

### Fixed

- A misleading exception when a non-100 continue response is returned before an upload 
  commences (#19)

### Deprecated

- Methods from `asyncio.StreamReader` will be removed from response streams 
  (`Response.stream`) which will only implement `anyio.abc.ByteReceiveStream` (#22)
