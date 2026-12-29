# PlotArmor web app

Needs Node 22.18 or later, and Google Chrome for the browser tests. [DESIGN.md](DESIGN.md) says how it looks and why.

```sh
npm ci
npm run dev                                        # with made-up records
PLOTARMOR_URL=http://127.0.0.1:8000 npm run dev    # with a running service or `plotarmor show`
npm run build                                      # into ../src/plotarmor/webapp, which is committed
npm run check                                      # all tests
```

The built app is a part of the Python package, so nobody needs Node to use it: `plotarmor demo --serve`, `plotarmor assess --serve` and `plotarmor show DIR` serve it from there. **After every change here run `npm run build` and commit `src/plotarmor/webapp/` too.** CI builds it again and fails if the files differ. A service hosts the same files at `/` and answers `index.html` for every path outside `/v1` that is not a file. The build works under `default-src 'self'`.

| Where | What |
|---|---|
| `src/api/` | The client for `/v1`. `types.ts` is generated from `../schemas`: run `npm run types` after a change |
| `src/lib/` | Everything that decides what is said, without React, with unit tests. `check-words.json` comes from `plotarmor.words`: run `../.venv/bin/python scripts/words.py` after a change |
| `src/ui/`, `src/pages/` | Components and pages |
| `tests/browser/report.spec.ts` | Runs the real `plotarmor assess` from `../.venv` and checks the page against its report |
| `tests/browser/demo.spec.ts` | Runs the real `plotarmor demo --serve` and follows every link from its first page |
| `mock/` | The example API, for development and tests only. `examples.py` builds the records with the real contracts and referee: `../.venv/bin/python mock/examples.py` |

| Dependency | Why |
|---|---|
| `react`, `react-dom` | The same as the main Neatlogs app |
| `@tanstack/react-router` | Typed addresses, and filters that live in them |
| `@tanstack/react-query` | Loading, error, retry and refresh of each part on its own |
| `@fontsource-variable/atkinson-*` | The two fonts, served from the build |
| `vite`, `@vitejs/plugin-react`, `typescript` | Build and types |
| `vitest`, `ajv` | Unit tests, and the examples against the schemas |
| `@playwright/test`, `@axe-core/playwright` | Browser tests and accessibility |
