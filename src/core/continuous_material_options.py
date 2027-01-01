"""Shared validation for continuous material mapping options."""
import math


def validate_contain_transform(*, repeat, fit_mode, rotation, direction, offset, bend):
    """Reject transforms whose coverage cannot be represented by the contain mask."""
    angle = math.radians(rotation + direction)
    if not repeat and fit_mode == "contain" and (
        tuple(offset) != (0, 0)
        or tuple(bend) != (0.0, 0.0)
        or not math.isclose(math.sin(angle), 0.0, abs_tol=1e-12)
        or not math.isclose(math.cos(angle), 1.0, abs_tol=1e-12)
    ):
        raise ValueError(
            "contain fit does not support rotation, offset, or bend when repeating is disabled"
        )
