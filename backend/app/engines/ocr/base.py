"""OCR engine interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import numpy as np


@dataclass
class OCRResult:
    text: str
    confidence: float
    blocks: list[dict] = field(default_factory=list)
    engine: str = "unknown"


class OCREngine(ABC):
    name: str = "base"

    @abstractmethod
    def extract_text(self, image: np.ndarray) -> OCRResult:
        """Run OCR on a BGR or grayscale OpenCV image array."""
