"""Pass rates of forward-step rules after an offline pass (spec 2026-12-26-forward-and-regime-gate)."""
import numpy as np
from statistics import NormalDist
rng=np.random.default_rng(1); M=400_000
SD=1.4*np.sqrt(1.3)            # per-trade sd, day-cluster design effect 1.3
z=NormalDist().inv_cdf
def run(mu_off,mu_fwd,n_off,k):
    se_o=SD/np.sqrt(n_off)
    need=max(z(1-.05/k)*se_o,0.18)     # LB>0 and PF>=1.3 (2R/-1R)
    mo=[]; got=0
    while got<M:
        x=rng.normal(mu_off,se_o,4_000_000); x=x[x>need]; mo.append(x); got+=len(x)
        if len(x)<50: return None
    mo=np.concatenate(mo)[:M]; res=[]
    for n in (30,60,100,150):
        se=SD/np.sqrt(n); mf=rng.normal(mu_fwd,se,M)
        half=(mf>0)&(mf>=mo/2)
        lb20=half&(mf>z(.80)*se)
        lb10=half&(mf>z(.90)*se)
        lb05=half&(mf>z(.95)*se)
        res.append((n,[round(100*v.mean()) for v in (mf>0,half,lb20,lb10,lb05)]))
    return round(mo.mean(),2),res
for lab,o,f in (("no edge",0,0),("edge died .3->0",.3,0),("edge halved .3->.15",.3,.15),("true .2",.2,.2),("true .3",.3,.3),("true .4",.4,.4)):
    for k in (1,5):
        r=run(o,f,100,k); print(lab,"k",k,"offline est",r[0],"| NET>0, half(now), +LB80, +LB90, +LB95"); print("   ",r[1])
