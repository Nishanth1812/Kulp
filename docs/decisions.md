# Decisions

Each entry: what was chosen, what else was possible, and why.

| Decision | Instead of | Why |
|---|---|---|
| Code decides, the model suggests | One agent that reasons about everything | A weak model cannot be trusted to reason over a whole repository |
| Groq, OpenRouter and Gemini through one OpenAI-style client | A library per provider | All three accept the same requests, so only the base URL and key differ |
| Code lives under `src/kulp/` | A package at the project root | Tests then import the installed package, as a user would |
| Dependencies split: base and `agent` | One list | The web page needs three libraries. Hosting it should not install the agent |
| Settings read once into one typed object | Reading `os.environ` where needed | A missing or bad value fails at start-up with its name, not halfway through a paid run |
| Secrets have `repr=False` | Plain fields | Printing the settings, or a traceback that includes them, does not leak keys |
| Sandbox drives the `docker` command | The Docker Python library, or folder mounts | One less dependency, and the same behaviour on Windows and Linux |
| Reading GitHub uses its REST API; writing uses GitHub's MCP server | One of the two for both | Reading is two simple requests; the plan calls for MCP for actions |
| The approval page has a password and CSRF protection | An unguessable link | Anyone with the link could otherwise approve |
| A tested revert is the fix of last resort | No fix when the model fails | It works without any model skill, and is labelled as a revert |

The full list with the reasoning behind each is in the [plan overview](superpowers/plans/2026-12-21-kulp-overview.md).

## Provider addresses

Checked against each provider's own documentation on 2026-12-21. They live in the `PROVIDERS` table in [config.py](../src/kulp/config.py).

| Provider | Base URL | Source |
|---|---|---|
| Groq | `https://api.groq.com/openai/v1` | [OpenAI compatibility](https://console.groq.com/docs/openai) |
| OpenRouter | `https://openrouter.ai/api/v1` | [Quickstart](https://openrouter.ai/docs/quickstart) |
| Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | [OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai) |

- Gemini's address contains `v1beta`. It is the one their documentation gives for OpenAI-style requests.
- Google recommends its own API to people not already using the OpenAI library. Kulp keeps one library for all three providers.
- OpenRouter also has an EU address for Business and Enterprise accounts. Kulp does not use it.
