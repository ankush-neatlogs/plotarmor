# PlotArmor web app

Needs Node 22.18 or later, and Google Chrome for the browser tests. [DESIGN.md](DESIGN.md) says how it looks and why.

```sh
npm ci
npm run dev                                        # with made-up records
PLOTARMOR_URL=http://127.0.0.1:8000 npm run dev    # with a running service
npm run build                                      # static files in dist/
npm run check                                      # all tests
```

The service hosts `dist/` at `/` and answers `index.html` for every path outside `/v1` that is not a file. The build works under `default-src 'self'`.

| Where | What |
|---|---|
| `src/api/` | The client for `/v1`. `types.ts` is generated from `../schemas`: run `npm run types` after a change |
| `src/lib/` | Everything that decides what is said, without React, with unit tests |
| `src/ui/`, `src/pages/` | Components and pages |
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
