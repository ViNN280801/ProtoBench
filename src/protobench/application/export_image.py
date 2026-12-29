"""Physical dimensions and cost of a single plot image."""

from __future__ import annotations

from dataclasses import dataclass
import math

DPI_PRESETS = (72, 96, 150, 200, 300, 450, 600, 900, 1200)
SCREEN_DPI = 96
PDF_DPI = 150
MM_PER_INCH = 25.4
MAX_WIDTH_MM = 10000.0
# Keep Qt's raster coordinates in range and bound a single ARGB32 allocation.
MAX_SIDE = 32767
MAX_PIXELS = 128_000_000
MIB = 1 << 20


@dataclass(frozen=True, slots=True)
class Resources:
    """Free memory and disk in bytes, CPU busy percentage. None means unknown."""

    memory: int | None = None
    disk: int | None = None
    cpu: float | None = None


@dataclass(frozen=True, slots=True)
class Estimate:
    file: tuple[int, int]
    memory: tuple[int, int]
    seconds: tuple[float, float]
    disk_required: int
    blocked: str | None


@dataclass(frozen=True, slots=True)
class ImagePlan:
    """Raster geometry or an A4 vector page. A zero width tracks the live plot."""

    dpi: int
    pixels: tuple[int, int] | None = None

    @classmethod
    def png(cls, width: int, height: int, dpi: int, width_mm: float = 0) -> ImagePlan:
        if width < 1 or height < 1 or width_mm < 0 or not math.isfinite(width_mm):
            raise ValueError("invalid image dimensions")
        # The default must round-trip even for tall, narrow plots.
        auto_mm = width * MM_PER_INCH / SCREEN_DPI
        if not width_mm or width_mm == round(auto_mm, 2):
            scale = dpi / SCREEN_DPI
        else:
            scale = width_mm * dpi / (MM_PER_INCH * width)
        return cls(dpi, (round(width * scale), round(height * scale)))

    @property
    def width_mm(self) -> float:
        assert self.pixels is not None
        return self.pixels[0] * MM_PER_INCH / self.dpi

    def __post_init__(self) -> None:
        if self.dpi not in DPI_PRESETS:
            raise ValueError("unsupported output resolution")

    @property
    def pixel_count(self) -> int:
        return math.prod(self.pixels) if self.pixels else 0

    @property
    def fits(self) -> bool:
        return self.pixels is None or (
            min(self.pixels) >= 1
            and max(self.pixels) <= MAX_SIDE
            and self.pixel_count <= MAX_PIXELS
        )

    def needs_confirmation(self, points: int) -> bool:
        return self.dpi >= 600 or self.pixel_count >= 8_000_000 or points >= 100_000

    def estimate(self, points: int, free: Resources = Resources()) -> Estimate:
        """Broad heuristics for line plots. Use a separate disk safety allowance.

        PNG encoding is dominated by raster size. Vector PDF records paths, so
        changing writer precision alone does not allocate a full-page bitmap.
        Allow for the picture, paths, encoding work space and one ARGB buffer.
        """
        pixels = self.pixel_count
        if self.pixels:
            file = (2048 + pixels // 250, 65536 + pixels // 4 + 12 * points)
            # Atomic save needs room for a complete (potentially noisy) new image.
            disk = MIB + math.ceil(4.1 * pixels)
        else:
            file = (4096 + 2 * points, 128 * 1024 + 80 * points)
            disk = MIB + 2 * file[1]
        memory = (4 * MIB + 4 * pixels + 24 * points, 16 * MIB + 6 * pixels + 160 * points)
        low = 0.002 + pixels / 60_000_000 + points / 2_000_000
        high = 0.4 + pixels / 6_000_000 + points / 75_000
        # Single-threaded encoding does not scale linearly with core count.
        # Leave the lower end unchanged. Busy hosts may take several times longer.
        if free.cpu is not None:
            high *= 1 + 3 * (free.cpu / 100) ** 3
        blocked = None
        if free.disk is not None and disk > free.disk:
            blocked = "disk"
        elif free.memory is not None:
            if memory[1] + 128 * MIB > free.memory:
                blocked = "memory"
            elif memory[1] > free.memory // 3:
                high *= 2
        elif memory[1] > 256 * MIB:
            blocked = "unknown_memory"
        return Estimate(file, memory, (low, high), disk, blocked)
