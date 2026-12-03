# Third-party notices

LMDash code, documentation and its two app marks (`web/public/mark.svg` and
`packaging/lmdash.svg`) are covered by [the project license](LICENSE). The app
uses system fonts; neither package includes a font, screenshot, engine, model,
or the website assets. The components below keep their upstream licenses.

## Dashboard code in both packages

The production JS includes the following packages and small generated runtime
helpers. The versioned `web/package-lock.json` records the inputs. The notices
for the emitted Vite polyfill and Rollup CommonJS helpers are taken from Vite's
`LICENSE.md`, not the rest of its build-time dependencies.

| Package | Reviewed version |
| --- | --- |
| npm:react | 19.3.1 |
| npm:react-dom | 19.3.1 |
| npm:scheduler | 0.28.0 |
| npm:lucide-react | 0.577.0 |
| npm:vite | 7.3.8 |

### MIT: React, React DOM, Scheduler, Vite polyfill, Rollup CommonJS helpers

```text
Copyright (c) Meta Platforms, Inc. and affiliates. (React, React DOM, Scheduler)
Copyright (c) 2019-present, VoidZero Inc. and Vite contributors (Vite)
Copyright (c) 2019 RollupJS Plugin Contributors (https://github.com/rollup/plugins/graphs/contributors)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### ISC and MIT: Lucide React and Feather-derived icons

```text
ISC License

Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2026 as part of Feather (MIT). All other copyright (c) for Lucide are held by Lucide Contributors 2026.

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.

---

The MIT License (MIT) (for portions derived from Feather)

Copyright (c) 2013-2026 Cole Bemis

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Python wheels redistributed in the Ubuntu `.deb`

Each listed wheel's original metadata and license files are shipped under
`/usr/lib/lmdash/vendor/<distribution>-<version>.dist-info/`. The corresponding
wheel SHA-256 pins are in `uv.lock`. The tarball does not vendor Python; its
installer resolves the locked runtime from the index or local `uv` cache.

| Distribution | Version | Wheel license expression | License file under `.dist-info` |
| --- | --- | --- | --- |
| annotated-doc | 0.0.7 | MIT | `licenses/LICENSE` |
| annotated-types | 0.8.0 | MIT | `licenses/LICENSE` |
| anyio | 4.16.0 | MIT | `licenses/LICENSE` |
| click | 8.5.1 | BSD-3-Clause | `licenses/LICENSE.txt` |
| fastapi | 0.165.0 | MIT | `licenses/LICENSE` |
| h11 | 0.16.0 | MIT | `licenses/LICENSE.txt` |
| idna | 3.20 | BSD-3-Clause | `licenses/LICENSE.md` |
| opentelemetry-api | 1.45.2 | Apache-2.0 | `licenses/LICENSE` |
| pydantic | 2.14.4 | MIT | `licenses/LICENSE` |
| pydantic-core | 2.50.5 | MIT | `licenses/LICENSE` |
| starlette | 1.10.0 | BSD-3-Clause | `licenses/LICENSE.md` |
| typing-extensions | 4.16.0 | PSF-2.0 | `licenses/LICENSE` |
| typing-inspection | 0.4.5 | MIT | `licenses/LICENSE` |
| uvicorn | 0.54.0 | BSD-3-Clause | `licenses/LICENSE.md` |

Ubuntu's system packages are normal APT dependencies, not redistributed files.
`uv` is a build tool for the `.deb` and a user-supplied tarball prerequisite.

## Optional downloads, not redistributed by LMDash

- The [llama.cpp CPU starter](https://github.com/ggml-org/llama.cpp/releases/tag/b12359)
  comes from the upstream release. LMDash identifies llama.cpp under its
  [MIT license at the pinned revision](https://github.com/ggml-org/llama.cpp/blob/b1b770d90d94cad9e9ea5b993bdbc383a522fb28/LICENSE).
  The upstream binary archive is subject to its own bundled notices and dependencies.
- The [Qwen2.5-0.5B-Instruct GGUF](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/tree/9217f5db79a29953eb74d5343926648285ec7e67)
  is downloaded from the pinned upstream Hugging Face revision (Apache-2.0).

Neither is installed by APT or fetched when the dashboard opens. The starter
manifest in `lmdash/starter_assets.py` pins the filenames, sizes and SHA-256
hashes shown by LMDash. Other engines, integrations and models are separate
software and are not distributed in these packages.
