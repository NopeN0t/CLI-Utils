from pathlib import Path
from typing import Union
import json


class RamModel:
    def __init__(self, coefficient: float = 300, intercept: float = 0):
        self.coefficient = coefficient
        self.intercept = intercept
        self.alpha = 0.2
        self.safety_factor = 1.15  # 15% overestimate

    def _tojson(self) -> dict:
        return {
            "coefficient": self.coefficient,
            "intercept": self.intercept,
            "alpha": self.alpha,
            "safety_factor": self.safety_factor,
        }

    def estimate(self, megapixels: float) -> float:
        return self.coefficient * megapixels + self.intercept

    def update(self, megapixels: float, actual_ram: float):
        observed = max(0, (actual_ram - self.intercept) / megapixels)

        smoothed = self.coefficient * (1 - self.alpha) + observed * self.alpha

        # React quickly to underestimated memory requirements.
        # Reduce estimates more gradually.
        self.coefficient = max(smoothed, observed * self.safety_factor)

    def save(self, path: Union[Path, str]):
        if isinstance(path, str):
            path = Path(path)

        with open(path, "w", encoding="utf-8") as file:
            json.dump(self._tojson(), file, indent=4)

    def load(self, path: Union[Path, str]):
        if isinstance(path, str):
            path = Path(path)

        with open(path, "r", encoding="utf-8") as file:
            d = json.load(file)
            self.coefficient = d["coefficient"]
            self.intercept = d["intercept"]
            self.alpha = d["alpha"]
            self.safety_factor = d["safety_factor"]
