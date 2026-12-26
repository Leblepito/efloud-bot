"""Share of windows with enough BTC up and down days. Arg: folder of data.binance.vision spot BTCUSDT 1d zips."""
import glob
import sys
import zipfile

import numpy as np
import pandas as pd
d=sys.argv[1]; f=[]
for p in sorted(glob.glob(d+"/*.zip")):
    with zipfile.ZipFile(p) as z:
        x=pd.read_csv(z.open(z.namelist()[0]),header=None); x=x[pd.to_numeric(x[0],errors="coerce").notna()].astype(float)
        t=x[0]; t=np.where(t>1e14,t/1000,t); f.append(pd.Series(x[4].values,index=pd.to_datetime(t,unit="ms")))
c=pd.concat(f).sort_index(); full=pd.date_range(c.index[0],c.index[-1]); print(c.index[0],c.index[-1],"missing",len(full)-len(c),"dup",c.index.duplicated().sum())
r30=c/c.shift(30)-1; sma=c.rolling(200).mean()
defs={"30d ret >+5/<-5":(r30>.05,r30<-.05),"30d ret >+10/<-10":(r30>.1,r30<-.1),"SMA200":(c>sma,c<sma)}
for n,(u,dn) in defs.items():
    ok=(r30.notna()&sma.notna()); u=u[ok].astype(int); dn=dn[ok].astype(int); print(n,"share up %.2f down %.2f"%(u.mean(),dn.mean()))
    for w in (180,270,365):
        for need in (30,45):
            a=u.rolling(w).sum().dropna(); b=dn.rolling(w).sum().dropna(); print("  win",w,"need",need,"both ok %.0f%%"%(100*((a>=need)&(b>=need)).mean()),end="")
        print()
    for s,e in (("2025-06-13","2025-12-10"),("2025-12-10","2026-06-08"),("2026-06-08","2026-11-30")):
        print("  ",s,e,"up",u[s:e].sum(),"down",dn[s:e].sum(),"BTC %.0f%%"%(100*(c[e]/c[s]-1)))
