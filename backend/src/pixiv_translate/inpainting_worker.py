from __future__ import annotations


def telea_inpaint(
    image_bytes: bytes,
    mask_bytes: bytes,
    width: int,
    height: int,
    radius: int,
) -> bytes:
    """Run native OpenCV outside the PaddleOCR process.

    The final copy restores every unmasked source pixel, making the worker's
    mutation boundary explicit even if OpenCV changes implementation details.
    """
    import cv2
    import numpy as np

    source = np.frombuffer(image_bytes, dtype=np.uint8).reshape((height, width, 3)).copy()
    mask = np.frombuffer(mask_bytes, dtype=np.uint8).reshape((height, width)).copy()
    result = cv2.inpaint(source, mask, float(radius), cv2.INPAINT_TELEA)
    result[mask == 0] = source[mask == 0]
    return result.tobytes()
