"""The marker bundle adjustment: camera and marker poses (and optionally intrinsics) from marker corners, at metric scale.

For observation o of marker j in image i, corner k gives the residual
    r = (π(K, d, cameraFromWorld_i · worldFromMarker_j · (c_j·λ·X_k(s_j) + w_j·T_k)) − x_ok) / σ_o        (2 numbers, whitened)
where X_k(s) is the canonical corner model (cfcal.markers.corner_model), s_j the marker's `measuredSizeMm` or `sizeMm` and
λ_j = 1 unless marker j has a free scale (the scale diagnostic's refit, or a marker whose size the views contradict). The known s_j fix the metric scale; the six
gauge freedoms are fixed by holding each component's anchor marker at the identity (it has no pose parameters).

w_j is card j's twist (mm, #227): T_k = (0, 0, +1) for c0 and c2 and (0, 0, −1) for c1 and c3, out of the card's plane. Four
corners have exactly one shape that no plane absorbs (12 coordinates − 6 of the pose − 1 of the scale − 4 in the plane), and a
card that is bent, twisted or lifted off its support shows it: a bend along a diagonal is a twist at the corners, a bend along
an edge leaves them coplanar (it only draws them in by its second-order excess). c_j = √(1 − (w_j / (λ_j·s_j/2))²) draws the
corners in as the card twists, so that every edge keeps its printed length (paper does not stretch; cfcal.markers.card_corners):
the scale stays the printed edge's. A free twist has a Gaussian prior around 0, one more residual row (w_j / σ_w,j) per card. A
held twist is a number (0 by default).

Parameters, in this order: each free image's [φ, c] (worldFromCamera: R = exp([φ]×)·R₀, c the camera centre, mm), each free
marker's [φ, t] (worldFromMarker), each refined camera's [fx, fy, cx, cy, k1, k2, p1, p2] (k3 held; with square pixels, #216,
[f, cx, cy, k1, k2, p1, p2] and fx = fy = f), each free λ_j and each free w_j. Rotations are
rebased (R₀ ← R, φ ← 0) after every optimisation, so the Jacobian at the solution, and the covariance taken from it, are in
the schema's σ convention: δ about the world axes.

The Jacobian is analytic and sparse (each corner touches ≤ 6 + 6 + 8 + 1 + 1 parameters); `tests/test_solve.py` checks it
against finite differences.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import sparse
from scipy.optimize import least_squares
from scipy.sparse.linalg import splu

from cfcal.camera import Camera
from cfcal.markers import TWIST, corner_model
from cfcal.solve.geometry import exp_many, left_jacobian_many, skew_many
from cfcal.transforms import Pose

#: The intrinsics a self-calibration refines; k3 is held at its value (it is rarely determined by marker views).
INTRINSICS = ('fx', 'fy', 'cx', 'cy', 'k1', 'k2', 'p1', 'p2')
#: With square pixels (fx = fy = f, #216): the parameters, and for each of INTRINSICS the one it is.
SQUARE_INTRINSICS = ('f', 'cx', 'cy', 'k1', 'k2', 'p1', 'p2')
SQUARE_OF = (0, 0, 1, 2, 3, 4, 5, 6)
#: LSMR's inner tolerances: its defaults (1e-6) end the inner solves early and the trust region then stalls.
LSMR_OPTIONS = {'atol': 1e-12, 'btol': 1e-12, 'maxiter': 5000}
#: Huber by reweighting: at most this many weighted solves, until no weight moves by more than the tolerance.
IRLS_STEPS = 30
IRLS_TOLERANCE = 1e-6
#: The twist mode T_k (#227): c0 and c2 out of the card's plane by +w, c1 and c3 by −w.
TWIST_MODE = np.outer(TWIST, [0.0, 0.0, 1.0])
#: The most a twist may be of the card's half-size in the model (w / (λ·s/2)); the prior keeps real ones far below it.
MAX_TWIST_REL = 0.5


@dataclass
class Fit:
    nfev: int  # function evaluations, over every inner solve
    converged: bool
    steps: int  # reweighting steps (1 for linear)


@dataclass
class Observation:
    index: int  # into the session's observations
    image: str
    marker: str  # marker key, 'tag36h11:10'
    corners: np.ndarray  # (4, 2) px
    sigma: float  # per-axis 1σ (px) used to whiten
    camera: str


class Problem:
    """A least-squares problem over `observations`. Images and markers not in `free_images` / `free_markers` are held at
    their poses in `world_from_camera` / `world_from_marker` (the anchors, or everything known when refining one node)."""

    def __init__(self, observations: list[Observation], cameras: dict[str, Camera], sizes: dict[str, float],
                 world_from_camera: dict[str, Pose], world_from_marker: dict[str, Pose], free_images, free_markers,
                 free_intrinsics=(), scale_markers=(), scales: dict[str, float] | None = None, square_pixels: bool = False,
                 twist_prior: dict[str, float] | None = None, twists: dict[str, float] | None = None):
        self.obs = observations
        self.cameras = dict(cameras)
        self.world_from_camera = dict(world_from_camera)
        self.world_from_marker = dict(world_from_marker)
        self.free_images = list(free_images)
        self.free_markers = list(free_markers)
        self.free_intrinsics = list(free_intrinsics)
        self.square_pixels = bool(square_pixels)
        self.cam_width = len(SQUARE_INTRINSICS) if self.square_pixels else len(INTRINSICS)
        # λ per marker: free for scale_markers; any other marker's λ in `scales` is held (1 by default).
        self.scales = {k: float(v) for k, v in (scales or {}).items()}
        # w per marker: free, with the prior σ (mm), for the markers of twist_prior; any other's w in `twists` is held (0 by default).
        self.twists = {k: float(v) for k, v in (twists or {}).items()}
        prior = dict(twist_prior or {})

        n = len(observations)
        self.n_obs = n
        image_ids = sorted({o.image for o in observations})
        marker_ids = sorted({o.marker for o in observations})
        camera_ids = sorted({o.camera for o in observations})
        self._images, self._markers, self._cams = image_ids, marker_ids, camera_ids
        img_index = {k: i for i, k in enumerate(image_ids)}
        mk_index = {k: i for i, k in enumerate(marker_ids)}
        cam_index = {k: i for i, k in enumerate(camera_ids)}
        self.oi = np.array([img_index[o.image] for o in observations], dtype=int)
        self.om = np.array([mk_index[o.marker] for o in observations], dtype=int)
        self.oc = np.array([cam_index[o.camera] for o in observations], dtype=int)
        self.x_obs = np.array([o.corners for o in observations], dtype=float).reshape(n, 4, 2)
        self.w = 1.0 / np.array([o.sigma for o in observations], dtype=float)
        self.X0 = np.array([corner_model(sizes[o.marker]) for o in observations]).reshape(n, 4, 3)
        self.half = np.array([sizes[o.marker] / 2 for o in observations], dtype=float)  # s / 2 of each observation's card

        # Parameter layout: block start for each free node (−1 when fixed).
        start = 0
        self.img_col = np.full(len(image_ids), -1)
        for k in self.free_images:
            if k in img_index:
                self.img_col[img_index[k]] = start
                start += 6
        self.mk_col = np.full(len(marker_ids), -1)
        for k in self.free_markers:
            if k in mk_index:
                self.mk_col[mk_index[k]] = start
                start += 6
        self.cam_col = np.full(len(camera_ids), -1)
        for k in self.free_intrinsics:
            if k in cam_index:
                self.cam_col[cam_index[k]] = start
                start += self.cam_width
        self.scale_free = [k for k in marker_ids if k in set(scale_markers)]
        self.mk_scale_col = np.full(len(marker_ids), -1)
        for k in self.scale_free:
            self.mk_scale_col[mk_index[k]] = start
            start += 1
        self.is_scaled = self.mk_scale_col[self.om] >= 0
        self.twist_free = [k for k in marker_ids if k in prior]
        self.mk_twist_col = np.full(len(marker_ids), -1)
        for k in self.twist_free:
            self.mk_twist_col[mk_index[k]] = start
            start += 1
        self.is_twisted = self.mk_twist_col[self.om] >= 0
        self.twist_prior_w = np.array([1.0 / prior[k] for k in self.twist_free])  # the prior rows' weights (1 / σ_w)
        self.n_prior = len(self.twist_free)
        self.n_params = start
        self._load_references()

    # --- state ----------------------------------------------------------------------------------------------------------

    def _load_references(self) -> None:
        self.R0_img = np.array([self.world_from_camera[k].R for k in self._images]).reshape(-1, 3, 3)
        self.c0_img = np.array([self.world_from_camera[k].t for k in self._images]).reshape(-1, 3)
        self.R0_mk = np.array([self.world_from_marker[k].R for k in self._markers]).reshape(-1, 3, 3)
        self.t0_mk = np.array([self.world_from_marker[k].t for k in self._markers]).reshape(-1, 3)
        cams = [self.cameras[k] for k in self._cams]
        self.k0 = np.array([[c.fx, c.fy, c.cx, c.cy, c.distortion[0], c.distortion[1], c.distortion[2], c.distortion[3]] for c in cams])
        self.k3 = np.array([c.distortion[4] for c in cams])
        self.lambda0 = np.array([self.scales.get(k, 1.0) for k in self._markers])
        self.twist0 = np.array([self.twists.get(k, 0.0) for k in self._markers])

    def x0(self) -> np.ndarray:
        x = np.zeros(self.n_params)
        free = self.mk_scale_col >= 0
        x[self.mk_scale_col[free]] = self.lambda0[free]
        free = self.mk_twist_col >= 0
        x[self.mk_twist_col[free]] = self.twist0[free]
        return x

    def _unpack(self, x: np.ndarray):
        phi_i = np.zeros((len(self._images), 3))
        dc_i = np.zeros((len(self._images), 3))
        free = self.img_col >= 0
        if free.any():
            cols = self.img_col[free][:, None] + np.arange(6)
            block = x[cols]
            phi_i[free], dc_i[free] = block[:, :3], block[:, 3:]
        phi_m = np.zeros((len(self._markers), 3))
        dt_m = np.zeros((len(self._markers), 3))
        free = self.mk_col >= 0
        if free.any():
            cols = self.mk_col[free][:, None] + np.arange(6)
            block = x[cols]
            phi_m[free], dt_m[free] = block[:, :3], block[:, 3:]
        K = self.k0.copy()
        free = self.cam_col >= 0
        if free.any():
            cols = self.cam_col[free][:, None] + np.arange(self.cam_width)
            K[free] = x[cols][:, SQUARE_OF] if self.square_pixels else x[cols]
        lam = self.lambda0.copy()
        free = self.mk_scale_col >= 0
        lam[free] = x[self.mk_scale_col[free]]
        tw = self.twist0.copy()
        free = self.mk_twist_col >= 0
        tw[free] = x[self.mk_twist_col[free]]
        return phi_i, dc_i, phi_m, dt_m, K, lam, tw

    def update(self, x: np.ndarray) -> None:
        """Take x as the new state: rebase rotations, write poses, intrinsics and λ back."""
        phi_i, dc_i, phi_m, dt_m, K, lam, tw = self._unpack(x)
        R_i = exp_many(phi_i) @ self.R0_img
        c_i = self.c0_img + dc_i
        R_m = exp_many(phi_m) @ self.R0_mk
        t_m = self.t0_mk + dt_m
        for n, k in enumerate(self._images):
            if self.img_col[n] >= 0:
                self.world_from_camera[k] = Pose(R_i[n], c_i[n])
        for n, k in enumerate(self._markers):
            if self.mk_col[n] >= 0:
                self.world_from_marker[k] = Pose(R_m[n], t_m[n])
        for n, k in enumerate(self._cams):
            if self.cam_col[n] >= 0:
                fx, fy, cx, cy, k1, k2, p1, p2 = K[n]
                old = self.cameras[k]
                self.cameras[k] = Camera(old.width, old.height, float(fx), float(fy), float(cx), float(cy),
                                         (float(k1), float(k2), float(p1), float(p2), old.distortion[4]))
        for n, k in enumerate(self._markers):
            if self.mk_scale_col[n] >= 0 or k in self.scales:
                self.scales[k] = float(lam[n])
        for n, k in enumerate(self._markers):
            if self.mk_twist_col[n] >= 0 or k in self.twists:
                self.twists[k] = float(tw[n])
        self._load_references()

    def initial_vector(self) -> np.ndarray:
        """x for the current state: zeros for poses (they are the references), the intrinsics and λ as they are."""
        x = self.x0()
        for n in range(len(self._cams)):
            if self.cam_col[n] >= 0:
                k = self.k0[n]
                if self.square_pixels:  # a start with fx ≠ fy ties at their mean
                    k = np.concatenate([[(k[0] + k[1]) / 2], k[2:]])
                x[self.cam_col[n]:self.cam_col[n] + self.cam_width] = k
        return x

    # --- the model ------------------------------------------------------------------------------------------------------

    def _forward(self, x: np.ndarray, with_jacobian: bool, scale_all: bool = False):
        phi_i, dc_i, phi_m, dt_m, K, lam, tw = self._unpack(x)
        Ri_all = exp_many(phi_i) @ self.R0_img
        ci_all = self.c0_img + dc_i
        Rm_all = exp_many(phi_m) @ self.R0_mk
        tm_all = self.t0_mk + dt_m
        Rc, cc = Ri_all[self.oi], ci_all[self.oi]  # (n, 3, 3), (n, 3)
        Rm, tm = Rm_all[self.om], tm_all[self.om]
        lam_o, tw_o = lam[self.om], tw[self.om]
        q = np.clip(tw_o / (lam_o * self.half), -MAX_TWIST_REL, MAX_TWIST_REL)  # the twist over the card's half-size
        c = np.sqrt(1 - q * q)  # the draw-in that keeps the edges at their printed length
        X = self.X0 * (c * lam_o)[:, None, None] + tw_o[:, None, None] * TWIST_MODE
        RmX = np.einsum('nij,nkj->nki', Rm, X)  # (n, 4, 3)
        d = RmX + (tm - cc)[:, None, :]
        pc = np.einsum('nji,nkj->nki', Rc, d)  # Rcᵀ·d
        z = pc[..., 2]
        if np.any(z <= 1e-6):
            z = np.maximum(z, 1e-6)  # behind the camera: keep finite; such a state has huge residuals
        xn, yn = pc[..., 0] / z, pc[..., 1] / z
        Kc = K[self.oc]
        fx, fy, cx, cy, k1, k2, p1, p2 = (Kc[:, j][:, None] for j in range(8))
        k3 = self.k3[self.oc][:, None]
        r2 = xn * xn + yn * yn
        radial = 1 + r2 * (k1 + r2 * (k2 + r2 * k3))
        xd = xn * radial + 2 * p1 * xn * yn + p2 * (r2 + 2 * xn * xn)
        yd = yn * radial + p1 * (r2 + 2 * yn * yn) + 2 * p2 * xn * yn
        u = fx * xd + cx
        v = fy * yd + cy
        res = (np.stack([u, v], axis=-1) - self.x_obs) * self.w[:, None, None]
        if not with_jacobian:
            return res, None
        # d(u, v)/d(xn, yn): diag(fx, fy) · the distortion's Jacobian.
        dradial = k1 + r2 * (2 * k2 + 3 * k3 * r2)
        j00 = radial + 2 * xn * xn * dradial + 2 * p1 * yn + 6 * p2 * xn
        j01 = 2 * xn * yn * dradial + 2 * p1 * xn + 2 * p2 * yn
        j11 = radial + 2 * yn * yn * dradial + 6 * p1 * yn + 2 * p2 * xn
        A = np.empty(xn.shape + (2, 2))
        A[..., 0, 0], A[..., 0, 1] = fx * j00, fx * j01
        A[..., 1, 0], A[..., 1, 1] = fy * j01, fy * j11
        B = np.zeros(xn.shape + (2, 3))
        B[..., 0, 0] = 1 / z
        B[..., 0, 2] = -xn / z
        B[..., 1, 1] = 1 / z
        B[..., 1, 2] = -yn / z
        G = A @ B  # (n, 4, 2, 3): d(u, v)/d p_c
        GRt = G @ np.swapaxes(Rc, 1, 2)[:, None]  # d(u, v)/d p_world-ish: G·Rcᵀ
        w = self.w[:, None, None, None]
        blocks = {}
        free_i = self.img_col[self.oi] >= 0
        if free_i.any():
            Jl = left_jacobian_many(phi_i)[self.oi]
            d_phi_c = GRt @ skew_many(d) @ Jl[:, None]
            blocks['img'] = np.concatenate([d_phi_c, -GRt], axis=-1) * w  # (n, 4, 2, 6)
        free_m = self.mk_col[self.om] >= 0
        if free_m.any():
            Jl = left_jacobian_many(phi_m)[self.om]
            d_phi_m = -GRt @ skew_many(RmX) @ Jl[:, None]
            blocks['mk'] = np.concatenate([d_phi_m, GRt], axis=-1) * w
        if (self.cam_col >= 0).any():
            ki = np.zeros(xn.shape + (2, 8))
            ki[..., 0, 0], ki[..., 1, 1] = xd, yd
            ki[..., 0, 2], ki[..., 1, 3] = 1, 1
            ki[..., 0, 4], ki[..., 1, 4] = fx * xn * r2, fy * yn * r2
            ki[..., 0, 5], ki[..., 1, 5] = fx * xn * r2 * r2, fy * yn * r2 * r2
            ki[..., 0, 6], ki[..., 1, 6] = fx * 2 * xn * yn, fy * (r2 + 2 * yn * yn)
            ki[..., 0, 7], ki[..., 1, 7] = fx * (r2 + 2 * xn * xn), fy * 2 * xn * yn
            if self.square_pixels:
                ki = np.concatenate([ki[..., :1] + ki[..., 1:2], ki[..., 2:]], axis=-1)
            blocks['cam'] = ki * w
        if self.is_scaled.any() or scale_all:
            RmX0 = np.einsum('nij,nkj->nki', Rm, self.X0) / c[:, None, None]  # d(c·λ)/dλ = 1 / c
            blocks['scale'] = (GRt @ RmX0[..., None])[..., 0] * self.w[:, None, None]  # (n, 4, 2)
            if not scale_all:
                blocks['scale'] = blocks['scale'] * self.is_scaled[:, None, None]
        if self.is_twisted.any():
            dX = TWIST_MODE - self.X0 * (q / (self.half * c))[:, None, None]  # d(c·λ·X0 + w·T)/dw
            RmT = np.einsum('nij,nkj->nki', Rm, dX)
            blocks['twist'] = (GRt @ RmT[..., None])[..., 0] * self.w[:, None, None]  # (n, 4, 2)
        return res, blocks

    def _prior(self, x: np.ndarray) -> np.ndarray:
        """The twists' prior rows: w_j / σ_w,j."""
        if not self.n_prior:
            return np.zeros(0)
        return x[self.mk_twist_col[self.mk_twist_col >= 0]] * self.twist_prior_w

    def residuals(self, x: np.ndarray) -> np.ndarray:
        """The whitened corner residuals, then the twists' prior rows."""
        return np.concatenate([self._forward(x, False)[0].ravel(), self._prior(x)])

    def prior_residuals(self) -> np.ndarray:
        """The twists' prior rows at the current state."""
        return self._prior(self.initial_vector())

    def jacobian(self, x: np.ndarray) -> sparse.csr_matrix:
        _, blocks = self._forward(x, True)
        n = self.n_obs
        rows_base = np.arange(n * 8).reshape(n, 4, 2)
        rows, cols, vals = [], [], []

        def add(block, col_start, mask):
            if block is None or not mask.any():
                return
            width = block.shape[-1]
            r = np.broadcast_to(rows_base[mask][..., None], rows_base[mask].shape + (width,))
            c = np.broadcast_to(col_start[mask][:, None, None, None] + np.arange(width), r.shape)
            rows.append(r.ravel())
            cols.append(c.ravel())
            vals.append(block[mask].ravel())

        add(blocks.get('img'), self.img_col[self.oi], self.img_col[self.oi] >= 0)
        add(blocks.get('mk'), self.mk_col[self.om], self.mk_col[self.om] >= 0)
        if 'cam' in blocks:
            add(blocks['cam'], self.cam_col[self.oc], self.cam_col[self.oc] >= 0)
        if 'scale' in blocks:
            add(blocks['scale'][..., None], self.mk_scale_col[self.om], self.is_scaled)
        if 'twist' in blocks:
            add(blocks['twist'][..., None], self.mk_twist_col[self.om], self.is_twisted)
        if self.n_prior:
            rows.append(n * 8 + np.arange(self.n_prior))
            cols.append(self.mk_twist_col[self.mk_twist_col >= 0])
            vals.append(self.twist_prior_w)
        if rows:
            r, c, v = np.concatenate(rows), np.concatenate(cols), np.concatenate(vals)
        else:
            r = c = np.zeros(0, dtype=int)
            v = np.zeros(0)
        return sparse.csr_matrix((v, (r, c)), shape=(n * 8 + self.n_prior, self.n_params))

    # --- solving ----------------------------------------------------------------------------------------------------------

    def optimize(self, loss: str = 'linear', f_scale: float = 1.0, max_nfev: int = 100) -> 'Fit | None':
        """Minimise; the state is updated and rebased.

        `linear`: scipy least_squares (trf, the analytic sparse Jacobian, LSMR with tight tolerances: its defaults stop the
        inner solve early and the outer iteration stalls). `huber`: the Huber M-estimate on each corner's whitened error
        e = ‖r‖ (quadratic to f_scale, linear beyond), by iteratively reweighted least squares, each step the same linear
        least_squares with weights min(1, f_scale / e). scipy's own `loss='huber'` reaches the same minimum but, with the
        LSMR trust-region solver, did not converge in 3000 evaluations on a 24-image scene, where this takes ~70."""
        if self.n_params == 0:
            return None
        if loss == 'linear':
            r = self._least_squares(None, self.initial_vector(), max_nfev)
            self.update(r.x)
            return Fit(int(r.nfev), int(r.status) > 0, 1)
        if loss != 'huber':
            raise ValueError(f'Unknown loss {loss!r}.')
        x = self.initial_vector()
        weights = np.ones((self.n_obs, 4))
        nfev, ok, steps = 0, False, 0
        for steps in range(1, IRLS_STEPS + 1):
            r = self._least_squares(weights, x, max(10, max_nfev // 4))
            nfev += int(r.nfev)
            x = r.x
            e = np.linalg.norm(self._forward(x, False)[0], axis=-1)
            new = np.where(e <= f_scale, 1.0, f_scale / np.maximum(e, 1e-300))
            change = float(np.abs(new - weights).max())
            weights = new
            if change < IRLS_TOLERANCE and int(r.status) > 0:
                ok = True
                break
        self.update(x)
        return Fit(nfev, ok, steps)

    def _least_squares(self, weights, x0, max_nfev):
        if weights is None:
            fun, jac = self.residuals, self.jacobian
        else:
            root = np.sqrt(weights)
            rows = sparse.diags(np.concatenate([np.repeat(root.ravel(), 2), np.ones(self.n_prior)]))  # the prior rows unweighted

            def fun(x):
                return np.concatenate([(self._forward(x, False)[0] * root[..., None]).ravel(), self._prior(x)])

            def jac(x):
                return rows @ self.jacobian(x)
        return trf(fun, jac, x0, max_nfev)

    def scale_derivatives(self) -> np.ndarray:
        """(n, 4, 2): d(whitened residual)/dλ of each observation, were its own marker's scale free (the scale diagnostic)."""
        return self._forward(self.initial_vector(), True, scale_all=True)[1]['scale']

    def whitened(self) -> np.ndarray:
        """(n, 4, 2) whitened residuals at the current state."""
        return self._forward(self.initial_vector(), False)[0]

    def pixel_errors(self) -> np.ndarray:
        """(n, 4) corner reprojection errors (px) at the current state."""
        r = self.whitened() / self.w[:, None, None]
        return np.linalg.norm(r, axis=-1)

    def normal_factor(self):
        """J at the current state and a sparse LU of JᵀJ, or (J, None) when JᵀJ is singular (an unconstrained parameter)."""
        J = self.jacobian(self.initial_vector())
        N = (J.T @ J).tocsc()
        try:
            lu = splu(N)
        except RuntimeError:
            return J, None
        return J, lu

    def blocks(self, kind: str):
        """(key, column start, width) of each free parameter block of a kind: image, marker, scale, twist, camera."""
        if kind == 'image':
            return [(k, int(c), 6) for k, c in zip(self._images, self.img_col) if c >= 0]
        if kind == 'marker':
            return [(k, int(c), 6) for k, c in zip(self._markers, self.mk_col) if c >= 0]
        if kind == 'scale':
            return [(k, int(c), 1) for k, c in zip(self._markers, self.mk_scale_col) if c >= 0]
        if kind == 'twist':
            return [(k, int(c), 1) for k, c in zip(self._markers, self.mk_twist_col) if c >= 0]
        return [(k, int(c), self.cam_width) for k, c in zip(self._cams, self.cam_col) if c >= 0]

    def intrinsics_sigma(self, sd: np.ndarray) -> np.ndarray:
        """A camera block's σ in INTRINSICS order (fx and fy both σ(f) with square pixels)."""
        sd = np.asarray(sd, dtype=float)
        return sd[list(SQUARE_OF)] if self.square_pixels else sd


def diagonal_blocks(lu, n: int, spans: list[tuple[int, int]], batch: int = 600) -> list[np.ndarray]:
    """The diagonal blocks of (JᵀJ)⁻¹ for the column spans [(start, width)], solving `batch` columns at a time so that the
    full inverse is never held."""
    out = []
    pending = list(spans)
    while pending:
        group, width = [], 0
        while pending and width + pending[0][1] <= batch:
            group.append(pending.pop(0))
            width += group[-1][1]
        if not group:
            group.append(pending.pop(0))
            width = group[0][1]
        E = np.zeros((n, width))
        c = 0
        for start, w in group:
            E[start:start + w, c:c + w] = np.eye(w)
            c += w
        X = lu.solve(E)
        c = 0
        for start, w in group:
            out.append(X[start:start + w, c:c + w])
            c += w
    return out


def trf(fun, jac, x0, max_nfev: int):
    """scipy's trust-region reflective least squares on a sparse Jacobian (LSMR). With a single parameter (a held anchor
    marker's free scale in the size test) scipy's LSMR path builds a 2-D subspace in a 1-D space and raises IndexError
    (scipy 1.18), so one parameter goes to the exact solver on the dense Jacobian (#209 found it in the holdout re-solve)."""
    x0 = np.asarray(x0, dtype=float)
    if x0.size == 1:
        def dense(x):
            j = jac(x)
            return j.toarray() if sparse.issparse(j) else np.asarray(j)
        return least_squares(fun, x0, jac=dense, method='trf', x_scale='jac', tr_solver='exact',
                             max_nfev=max_nfev, ftol=1e-12, xtol=1e-12, gtol=1e-12)
    return least_squares(fun, x0, jac=jac, method='trf', x_scale='jac', tr_solver='lsmr', tr_options=LSMR_OPTIONS,
                         max_nfev=max_nfev, ftol=1e-12, xtol=1e-12, gtol=1e-12)
