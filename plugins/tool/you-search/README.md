# You.com Search

QwenPaw tool plugin for You.com Search over MCP.

## Tools

- `you_search`: search the web with `query` and `intent`; returns ranked evidence with titles, URLs and highlight passages. Optional `count`, `freshness`, `offset`, `extraction`, `extraction_source`, `knowledge`, `safesearch`, `exclude_domains`.
- `you_extract`: read one to six webpages or PDFs in `requests` (each `{url, document_intent}`) and return Markdown passages with `intent_match_score` and `meets_intent`.

It also registers the bundled `you-web` skill.

## Configuration

Set `api_key` (or the `YDC_API_KEY` environment variable) to use the authenticated endpoint:

| Field | Default | Notes |
| --- | --- | --- |
| `api_key` | empty | Optional. Falls back to `YDC_API_KEY`. Without a key, both tools use the free keyless endpoint. |
| `base_url` | `https://api.ydc-infra.ai/mcp` | Or `https://api.you.com/mcp`. The free endpoint is derived by appending `/free`. |

`you_search` and `you_extract` have separate tool settings; configure `api_key` on each one.

### Free mode (no API key)

Without a key, calls go to `{base_url}/free` (no Authorization header). That endpoint speaks the legacy contract:

- `you_search` ignores `intent` and sends only `query`, `count` and `freshness`.
- `you_extract` reads one URL per call, ignores `document_intent` and returns no intent score.
- About 100 queries per day with tight rate limits.

## Test

From the repository root:

```sh
python -m unittest discover -s plugins/tool/you-search/tests -t plugins/tool/you-search/tests -v
qwenpaw plugin validate plugins/tool/you-search
python -m qwenpaw.plugins.check plugins/tool/you-search
```
