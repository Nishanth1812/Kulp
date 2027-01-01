# Decisions

Each entry: what was chosen, what else was possible, and why.

| Decision | Instead of | Why |
|---|---|---|
| Code decides, the model suggests | One agent that reasons about everything | A weak model cannot be trusted to reason over a whole repository |
| Groq and OpenRouter share one OpenAI-style client | A library for each | Both accept the same requests, so only the base URL and key differ |
| Gemini uses Google's `google-genai` library (Interactions API) | Google's OpenAI-style address | The official route, with fewer surprises. It costs one more dependency and a second client |
| Gemini requests are not stored (`store=False`) | Google's default, which keeps them 1 to 55 days | Prompts contain code from the target project |
| No `temperature` for Gemini | Setting it like the others | Newer Gemini models ignore it, and future ones may reject it |
| Code lives under `src/kulp/` | A package at the project root | Tests then import the installed package, as a user would |
| Dependencies split: base and `agent` | One list | The web page needs three libraries. Hosting it should not install the agent |
| The agent's settings are read once into one typed object; the command line and web page read their own few (database, page password, links) | Reading `os.environ` everywhere | A missing or bad value fails at start-up with its name, not halfway through a paid run |
| Secrets have `repr=False` | Plain fields | Printing the settings, or a traceback that includes them, does not leak keys |
| Sandbox image is uv's full image with Python 3.12 included | The bare uv image | Python is not downloaded during each install, and git and a compiler are there |
| The sandbox server gets no keys from the client | Passing the whole environment | The part that handles untrusted code has nothing worth stealing |
| The model answers in a code block, YES/NO or `NAME: value` lines | JSON mode or tool calling | Weak and free models do these unreliably, and not every provider offers them |
| Sandbox drives the `docker` command | The Docker Python library, or folder mounts | One less dependency, and the same behaviour on Windows and Linux |
| Reading GitHub uses its REST API; writing uses GitHub's MCP server | One of the two for both | Reading is two simple requests; the plan calls for MCP for actions |
| Evidence is attached as a pull request artifact, over REST, with a comment as the fallback | Files committed to the branch; a gist | Committed files would be merged into the project; a gist needs another permission. Artifacts are a preview feature, so there is a fallback |
| Code that talks to an outside service is also checked against the real service, outside `tests/` | Only made-up answers in unit tests | Unit tests cannot show that our idea of the service is right. It found a lost token on renamed repositories |
| The approval page has a password and CSRF protection | An unguessable link | Anyone with the link could otherwise approve |
| A tested revert is the fix of last resort | No fix when the model fails | It works without any model skill, and is labelled as a revert |
| Releases newer than the commit under test are ignored | Trying every release, or only those in the commit's history | A later release may contain the fix; one on a release branch is still useful |
| An old commit gets an environment built from an exact package list, without the project in it | One install that resolves and runs together | It can be shared between commits, and a project cannot tamper with what later commits use |
| Python 3.14 is not offered to old commits | Listing it as the plan did | The `uv` in the image can only fetch a beta of it |
| Releases are tried in growing steps (1st, 2nd, 4th, 8th...) and then the oldest | The newest ten, one by one, as the plan had it | Each check takes minutes, and projects that release often put ten releases within a few months |
| Git commands on the checkout run with hooks switched off | Trusting the machine's git setup | The repository is a stranger's and these commands run outside Docker |
| Old commits never get packages from before April 2020 | Always using the commit's own date | Nothing could be installed before 2019; April 2020 packages work on the oldest Python here |
| A test that fails the same way on the release the reporter says works is set aside | Accepting every test that fails today | Running it tells a faulty test from a real one without a model; if nothing else turns up it is still used, because reporters can be wrong |
| An answer from a test that also fails on the reporter's working version is only a suspect | Naming it as the culprit | It contradicts the report, and such a test is often faulty |
| A commit that passes the first two checks but not the third is shown as an unconfirmed suspect | Saying only "not sure" | It is a useful lead, and the label and exit code keep it apart from an answer |
| A suspect whose revert conflicts is reverted again keeping the later text (`-X ours`) | Letting the older text win, or applying the commit's hunks wherever they fit | Plain reverts often conflict over changelogs; both alternatives confirmed a wrong commit in the review, so more cases stay "suspect" instead |
| A candidate fix is built as a git commit | Editing files in the checkout, as the plan had it | A symbolic link in a stranger's repository could send a write anywhere on this machine |
| A fix must not reduce how many of the project's tests pass | Only comparing the lists of failures | Tests that stop running appear in neither list |
| The undone culprit never deletes a file | Applying the whole revert | A fix can only carry new file contents; the checks decide whether keeping a file is enough |
| The project's tests keep going when one test file cannot be imported | Stopping there, as pytest does by default | One missing optional package would mean no test runs, so no fix could be checked |

The full list with the reasoning behind each is in the [plan overview](superpowers/plans/2026-12-21-kulp-overview.md).

## Provider addresses

Checked against each provider's own documentation on 2026-12-21.

| Provider | How Kulp calls it | Source |
|---|---|---|
| Groq | `openai` library at `https://api.groq.com/openai/v1` | [OpenAI compatibility](https://console.groq.com/docs/openai) |
| OpenRouter | `openai` library at `https://openrouter.ai/api/v1` | [Quickstart](https://openrouter.ai/docs/quickstart) |
| Gemini | `google-genai` library, `client.interactions.create` | [Getting started](https://ai.google.dev/gemini-api/docs/get-started), [Interactions API](https://ai.google.dev/gemini-api/docs/interactions) |

The two addresses live in the `PROVIDERS` table in [config.py](../src/kulp/config.py). Gemini has none there because Google's library knows its own.

- Google calls its older `generateContent` API legacy (still supported) and recommends the Interactions API for new projects.
- Checked offline with a fake server: `google-genai` 3.12.0 sends `store=false`, retries after a "too many requests" reply and returns the text as `output_text`. No real call has been made yet.
- OpenRouter also has an EU address for Business and Enterprise accounts. Kulp does not use it.
