# Third-party software

The installer downloads these packages from PyPI, pinned by version and hash in `deploy/requirements.lock`. They are not
part of this repository or of its release files.

| Package | License |
| --- | --- |
| annotated-doc, annotated-types, anyio, fastapi, h11, pydantic, pydantic-core, typing-inspection | MIT |
| click, httpcore, httpx, idna, starlette, uvicorn | BSD-3-Clause |
| certifi | MPL-2.0 |
| opentelemetry-api | Apache-2.0 |
| typing-extensions | PSF-2.0 |

Home Services can run these programs when they are installed on the computer: restic (BSD-2-Clause) and FFmpeg
(LGPL/GPL). They are not included.
