"""False pass when the forward rule is looked at after every trade (same spec)."""
import numpy as np
from statistics import NormalDist
rng=np.random.default_rng(2); SD=1.4*np.sqrt(1.3); z=NormalDist().inv_cdf; M=20000
for k in (1,5):
    need=z(1-.05/k)*SD/10; x=rng.normal(0,SD/10,20_000_000 if k==5 else 2_000_000); mo=x[x>need][:M]
    r=rng.normal(0,SD,(M,300)).astype('f4'); c=r.cumsum(1)/np.arange(1,301)
    for a,b in ((30,30),(30,100),(100,100),(100,300)):
        print(k,"n",a,"look every trade to",b,round(100*(c[:,a-1:b]>=mo[:,None]/2).any(1).mean()))
