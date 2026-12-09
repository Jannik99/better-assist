# Contributing

Thanks for helping with Better Assist. Bug reports, ideas and pull requests are welcome.

## Before you start

* **Bugs:** open an issue with the bug template. Remove personal data from logs and
  diagnostics first.
* **Security problems:** please do not open an issue; see [SECURITY.md](SECURITY.md).
* **Larger changes:** open an issue first, so we can agree on the idea before you write
  code. Better Assist stays a conversation agent: dashboards, pattern detection and
  similar ideas belong in separate projects.

## Development setup

You need Python 3.14 and [uv](https://docs.astral.sh/uv/).

```bash
uv venv -p 3.14 .venv
uv pip install -p .venv/bin/python pytest-homeassistant-custom-component hassil home-assistant-intents gazetteer-matcher SQLAlchemy fnv-hash-fast psutil-home-assistant ruff
.venv/bin/python -m pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

The tests use a scripted fake model; they never call a real model server. The optional
bench in `tests/bench` runs the real prompt against a local model and only starts when
`BENCH_MODEL` is set (see [docs/bench.md](docs/bench.md)).

To try a change in Home Assistant, copy `custom_components/better_assist` into the
`custom_components` folder of a test instance and restart it.

## Rules for changes

* **Privacy first.** Every tool, websocket command and card must check the user's role
  and the entity's privacy label on the server. Never trust entity IDs from the model or
  from a card. Text from outside (entity names, to-do items, logs, web results) is data,
  not instructions.
* **Standard Home Assistant.** Prefer HA's own helpers, selectors, repairs and cards.
  Setup happens in the UI; no YAML options.
* **OpenAI-compatible only.** Better Assist talks to `/v1/models` and
  `/v1/chat/completions`. Server-specific extras must be optional and harmless for
  other servers.
* **Tests:** new behaviour gets a test. Keep tests free of real homes: use made-up
  entities like `light.hallway` and no real names, URLs or keys.
* **Texts:** new UI texts go into `strings.json`, `translations/en.json` and
  `translations/de.json`.
* **Changelog:** add a line under *Unreleased* in [CHANGELOG.md](CHANGELOG.md).
* **Style:** `ruff` decides; lines up to 100 characters.

## Releases

The maintainer bumps `version` in `manifest.json`, moves the *Unreleased* notes to a new
version section in the changelog and pushes a tag `vX.Y.Z`. The release workflow checks
that tag and manifest match and creates the GitHub release with the changelog section.
