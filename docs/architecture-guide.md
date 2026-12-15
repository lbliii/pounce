# How Pounce works

ServerConfig fixes the worker configuration before the listener accepts requests. The worker turns HTTP input into ASGI events. The app sends body chunks. The worker owns disconnect and shutdown handling. A proxy may still buffer the response.

## Follow a change

Stop the client during a stream. Verify disconnect, bounded draining and a clean next request. Repeat with the deployed worker model and proxy before switching traffic.

Start with the [focused tests](../tests/integration/test_asgi_compliance.py) and the [design or integration notes](../docs/design/core-contract.md).
Exercise the [first example](../README.md) from an installed package as well.

## Publish the guide

Edit public Markdown in [site/content](../site/content). Engineering notes stay outside
the public mount. The [Pages workflow](../.github/workflows/pages.yml) builds the
site in a separate Furatena environment on free-threaded Python 3.14.
Preview from the repository root using the same [publisher versions](../site/publisher.txt)
as CI. Use a separate environment so the guide does not change the project's dependencies.

```sh
uv venv --python 3.14t .publisher/.venv
uv pip install --python .publisher/.venv/bin/python -r site/publisher.txt
uv pip check --python .publisher/.venv/bin/python
export PYTHON_GIL=0
.publisher/.venv/bin/fura --app-root site serve --author
```

Stop the preview and run the following from the same shell for a static build.
A fresh directory keeps prior exports out of the artifact.

```sh
export FURA_OUTPUT_ROOT="$(mktemp -d)"
fura=.publisher/.venv/bin/fura
"$fura" --app-root site check --content-only --warnings-as-errors
"$fura" --app-root site export --fresh --base-path /pounce --base-url https://lbliii.github.io/pounce
.publisher/.venv/bin/python site/verify_pages.py
```

Before switching, compare the guide, Markdown copy and search entry. Check a
deep link from the prior release. If a route or visibility check fails, restore
the last verified Pages artifact and revert the publishing change.
