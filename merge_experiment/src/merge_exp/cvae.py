"""Conditional residual model with a learned action-dependent prior."""

from copy import deepcopy
from dataclasses import dataclass

import numpy as np
from scipy.special import logsumexp
from scipy.stats import norm
import torch
from torch import nn


def network(inputs, outputs):
    return nn.Sequential(nn.Linear(inputs, 64), nn.SiLU(),
                         nn.Linear(64, 64), nn.SiLU(), nn.Linear(64, outputs))


def gaussian(layer, inputs):
    mean, log_variance = layer(inputs).chunk(2, dim=-1)
    return mean, log_variance.clamp(-8, 5)


class CVAE(nn.Module):
    def __init__(self, n_features, n_residuals, latent=3):
        super().__init__()
        context_width = n_features + 1
        self.encoder = network(context_width + n_residuals, 2 * latent)
        self.prior = network(context_width, 2 * latent)
        self.decoder = network(context_width + latent, 2 * n_residuals)

    def objective(self, x, residual, noise=None):
        q_mean, q_logvar = gaussian(self.encoder, torch.cat((x, residual), dim=-1))
        p_mean, p_logvar = gaussian(self.prior, x)
        if noise is None:
            noise = torch.randn_like(q_mean)
        latent = q_mean + noise * (0.5 * q_logvar).exp()
        r_mean, r_logvar = gaussian(self.decoder, torch.cat((x, latent), dim=-1))
        nll = 0.5 * (np.log(2 * np.pi) + r_logvar
                     + (residual - r_mean).square() * (-r_logvar).exp()).sum(-1)
        kl = 0.5 * (p_logvar - q_logvar - 1
                    + (q_logvar - p_logvar).exp()
                    + (q_mean - p_mean).square() * (-p_logvar).exp()).sum(-1)
        return nll.mean(), kl.mean()


@dataclass(frozen=True)
class DiagonalMixture:
    means: np.ndarray
    variances: np.ndarray

    def samples(self, count, rng):
        indexes = (np.arange(count) if count == len(self.means)
                   else rng.integers(len(self.means), size=count))
        samples = self.means[indexes] + np.sqrt(self.variances[indexes]) * rng.normal(
            size=(count, self.means.shape[1])
        )
        return samples, np.full(count, 1 / count)

    def likelihood(self, z, reference_accel, phi, dt, sigma):
        projection = phi.sum(axis=0) * dt
        means = reference_accel.sum() * dt + self.means @ projection
        sd = np.sqrt(self.variances @ (projection ** 2) + sigma ** 2)
        # Average over samples of the conditional prior. Integrate the decoder's
        # diagonal Gaussian analytically for this linear observation.
        return logsumexp(norm.logpdf(np.asarray(z)[..., None], means, sd),
                         axis=-1) - np.log(len(means))


def scale_from(values):
    scale = values.std(axis=0)
    return values.mean(axis=0), np.where(scale < 1e-9, 1, scale)


class ResidualPredictor:
    def __init__(self, state):
        self.x_center, self.x_scale = state["feature_scaler"]
        self.r_center, self.r_scale = state["residual_scaler"]
        self.latent = state["latent"]
        self.network = CVAE(len(self.x_center), len(self.r_center), self.latent)
        self.network.load_state_dict(state["weights"])
        self.network.eval()

    @classmethod
    def load(cls, path):
        return cls(torch.load(path, map_location="cpu", weights_only=False))

    def condition(self, x, action, rng, count):
        return self.conditions(np.asarray(x)[None], action, rng, count)[0]

    @torch.inference_mode()
    def conditions(self, x, action, rng, count):
        x = np.column_stack(((x - self.x_center) / self.x_scale, np.full(len(x), action)))
        context = torch.as_tensor(x, dtype=torch.float32)
        p_mean, p_logvar = gaussian(self.network.prior, context)
        noise = torch.as_tensor(rng.standard_normal((len(x), count, self.latent)), dtype=torch.float32)
        latent = p_mean[:, None, :] + noise * (0.5 * p_logvar[:, None, :]).exp()
        features = context[:, None, :].expand(-1, count, -1)
        r_mean, r_logvar = gaussian(self.network.decoder, torch.cat((features, latent), dim=-1))
        means = r_mean.numpy() * self.r_scale + self.r_center
        variances = r_logvar.exp().numpy() * self.r_scale ** 2
        return [DiagonalMixture(m, v) for m, v in zip(means, variances)]


def train(train_data, validation, seed, *, epochs=100, patience=12, latent=3):
    torch.manual_seed(seed)
    feature_scaler = scale_from(train_data["x"])
    residual_scaler = scale_from(train_data["r"])

    def tensors(data):
        x = (data["x"] - feature_scaler[0]) / feature_scaler[1]
        r = (data["r"] - residual_scaler[0]) / residual_scaler[1]
        features = np.column_stack((x, data["action"]))
        return tuple(torch.as_tensor(a, dtype=torch.float32) for a in (features, r))

    x, r = tensors(train_data)
    xv, rv = tensors(validation)
    network = CVAE(train_data["x"].shape[1], r.shape[1], latent)
    optimizer = torch.optim.Adam(network.parameters(), lr=0.001)
    valid_rng = torch.Generator().manual_seed(seed + 1)
    noise = torch.randn((4, len(xv), latent), generator=valid_rng)
    best, best_epoch, best_weights, history = np.inf, 0, None, []
    for epoch in range(1, epochs + 1):
        network.train()
        totals = np.zeros(2)
        for ids in torch.randperm(len(x)).split(128):
            optimizer.zero_grad()
            nll, kl = network.objective(x[ids], r[ids])
            (nll + kl).backward()
            optimizer.step()
            totals += np.array([nll.item(), kl.item()]) * len(ids)
        network.eval()
        with torch.no_grad():
            valid = np.array([tuple(v.item() for v in network.objective(xv, rv, draw))
                              for draw in noise]).mean(axis=0)
        score = float(valid.sum())
        if not np.isfinite(score):
            raise RuntimeError(f"non-finite CVAE validation objective at epoch {epoch}")
        history.append(dict(seed=seed, epoch=epoch,
                            train_nll=totals[0] / len(x), train_kl=totals[1] / len(x),
                            validation_nll=valid[0], validation_kl=valid[1], validation_objective=score))
        if score < best:
            best, best_epoch, best_weights = score, epoch, deepcopy(network.state_dict())
        if epoch >= best_epoch + patience:
            break
    return dict(weights=best_weights, latent=latent, feature_scaler=feature_scaler,
                residual_scaler=residual_scaler, seed=seed, best_epoch=best_epoch,
                validation_objective=best), history
