# Domain docs

Single context. Skills that look for `GLOSSARY.md` use `CONTEXT.md` instead; do not create a second glossary.

- `CONTEXT.md`: domain language, plus which config keys are live or inert. Use its terms and avoid the ones it
  lists under "Avoid". In particular, breaker OPEN means trading is allowed.
- `docs/adr/`: decisions. Read the ones for the area you touch, and say so explicitly when a proposal contradicts one.
  ADR-0003 gates every risk or edge change; ADR-0011 defines when an edge may go live.
- `collab/STATUS.md`: the only source for current live state.
