"""Shared projection of measured speed and gap changes onto conditional motion densities."""
from functools import lru_cache
import numpy as np
from scipy.special import logsumexp
from merge_exp.response import basis
from round12_common import directory

H=np.array([[.1]*10,-np.arange(9.5,0,-1)*.01])
P=H@basis(.1)[:10]


@lru_cache(maxsize=1)
def noise():
    with np.load(directory("data")/"validation.npz") as d:
        residual=d["a"][:,:10]-d["reference"][np.arange(len(d["a"])),d["action"],:10]
        errors=(residual-d["r"]@basis(.1)[:10].T)@H.T
    return np.cov(errors.T)+np.eye(2)*1e-7


def logpdf(cond,delta,z):
    mu=cond.means@P.T+H@delta[:10]
    if hasattr(cond,"variances"):
        cov=(P*cond.variances[:,None,:])@P.T+noise()
        logw=-np.log(len(mu))
    else:
        cov=P@cond.covariances@P.T+noise()
        with np.errstate(divide="ignore"):
            logw=np.log(cond.weights)
    diff=np.asarray(z)[...,None,:]-mu
    quadratic=np.einsum("...ki,kij,...kj->...k",diff,np.linalg.inv(cov),diff)
    return logsumexp(logw-.5*(np.linalg.slogdet(cov)[1]+quadratic),axis=-1)-np.log(2*np.pi)


def evidence(log_ratio):
    return np.where(log_ratio< -np.log(2),0,np.where(log_ratio>np.log(2),2,1))


def identity(p,prior,k,y,rival=None):
    if k is None or y is None:
        return dict(support="none" if k is None and y is None else "forced",gap=k if y is None else y,
                    qk=k,qy=y,D=None,residual=None,threshold=None,change=None)
    d=y-k
    gap=(1-p)*k+p*y
    frozen=(1-prior)*k+prior*y
    direct=gap-frozen
    residual=abs(direct-(p-prior)*d)
    assert residual<=1e-10 and abs(direct)<=abs(p-prior)+1e-10
    threshold=(rival-k)/d if rival is not None and d else None
    return dict(support="both",gap=gap,frozen_gap=frozen,qk=k,qy=y,D=d,pD=p*d,
                residual=residual,change=direct,threshold=threshold,
                direction="flat" if not d else "above" if d>0 else "below")

