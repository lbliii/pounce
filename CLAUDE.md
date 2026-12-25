# Pounce

Agent instructions: [AGENTS.md](AGENTS.md).

Maps are generated from `.stewards/manifest.toml`. Refresh with `uv run python .stewards/project.py`.

```bash
make preflight
make test
```

Product, design, and security principles live in [docs/PRODUCT.md](docs/PRODUCT.md),
[docs/DESIGN.md](docs/DESIGN.md), and [SECURITY.md](SECURITY.md).
Persona-based end-to-end verification skills live in
[.cursor/skills/verify-pounce/SKILL.md](.cursor/skills/verify-pounce/SKILL.md)
(Codex symlink at `.agents/skills/verify-pounce`); run
`make verify-personas CHIRP=<chirp checkout> FURATENA=<furatena checkout>`.
CI baseline: [docs/maintenance/BASELINE.md](docs/maintenance/BASELINE.md).
