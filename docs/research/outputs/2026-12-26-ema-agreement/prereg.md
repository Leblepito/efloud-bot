Written before any result of this study was read.
Rule C1: take a bot trade opened on UTC day D only if its direction equals the daily EMA 10/50 sign at the close of day D-1
   (same symbol, Binance USD-M daily closes; the rule of the daily trend shadow). Entry, stop, targets and costs stay as recorded.
Trades: outputs/2026-12-26-entry-vs-random (live config and L3, 10 symbols, 2025-06-13..2025-12-10 and 2025-12-10..2026-06-08). No new run.
H1 (main) live entry: C1 trades have mean NET R > 0.
H2 the filter informs: mean NET R (agree) - (disagree) > 0 with the day-clustered 95% interval above 0.
Same two questions for L3. The windows were read before by both strategies, so a pass here would only justify a full gate run.
Limit: a refused trade could have freed the symbol for a later one; a filter on recorded trades does not model that.
