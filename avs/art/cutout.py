"""Rigid cutouts with an optional stationary foreground (OpenCV + NumPy)."""
from dataclasses import dataclass

import cv2 as cv
import numpy as np


@dataclass
class Cutout:
    """Prepared BGR layers. Masks use 0 for transparent and 255 for opaque."""

    background: np.ndarray
    sprite: np.ndarray
    foreground: np.ndarray | None

    @classmethod
    def prepare(cls, clean, artwork, matte, holdout=None):
        """Pack premultiplied color so interpolation cannot pull in the old backdrop."""
        if clean.ndim != 3 or clean.shape[2] != 3 or clean.shape != artwork.shape:
            raise ValueError("expected matching H x W x 3 plates")
        if matte.shape != clean.shape[:2] or (holdout is not None and holdout.shape != matte.shape):
            raise ValueError("masks must match plate dimensions")
        if any(a.dtype != np.uint8 for a in (clean, artwork, matte, holdout) if a is not None):
            raise ValueError("expected uint8 plates and masks")
        alpha = matte[..., None].astype(np.float32) / 255
        sprite = np.concatenate((artwork * alpha, alpha), axis=2)
        front = None if holdout is None else holdout[..., None].astype(np.float32) / 255
        return cls(clean.copy(), sprite, front)

    def paint(self, target, pivot, degrees, *, offset=(0, 0), extend=False):
        """Rotate counterclockwise about an image-space pivot and then translate.

        The original target supplies the foreground. Use extend only for cropped
        sprites that continue past the frame.
        """
        if target.shape != self.background.shape or target.dtype != np.uint8:
            raise ValueError("target must match the prepared plate")
        matrix = cv.getRotationMatrix2D(pivot, degrees, 1.0)
        matrix[:, 2] += offset
        moved = cv.warpAffine(self.sprite, matrix, target.shape[1::-1],
                              borderMode=cv.BORDER_REPLICATE if extend else cv.BORDER_CONSTANT)
        result = moved[..., :3] + self.background * (1 - moved[..., 3:])
        if self.foreground is not None:
            result += (target - result) * self.foreground
        target[:] = np.rint(result).clip(0, 255).astype(np.uint8)
