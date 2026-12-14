"""Application configuration via pydantic-settings."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Where to look for the Lean + Mathlib project when NOTES2LATEX_LEAN_PROJECT_DIR is not set.
# Relative paths are resolved from the folder the server is started in.
LEAN_PROJECT_CANDIDATES = (
    Path("lean_verifier"),  # inside the notes2latex folder
    Path("../lean_verifier"),  # next to it: SLean/notes2latex + SLean/lean_verifier
    Path(r"D:\Users\Zhanna\Documents\SLean\lean_verifier"),  # this machine's layout
)


def find_lean_project(candidates: tuple[Path, ...] = LEAN_PROJECT_CANDIDATES) -> Path:
    """Return the first candidate that is a Lake project, or the first one if none is."""
    for path in candidates:
        if (path / "lakefile.toml").is_file() or (path / "lakefile.lean").is_file():
            return path
    return candidates[0]  # the runner then reports clearly that no project was found


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="NOTES2LATEX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM settings
    model: str = "openrouter/google/gemini-3-flash-preview"
    # Tried in order if the main model keeps failing, e.g. '["openai/gpt-4o"]' (JSON list)
    fallback_models: list[str] = []
    temperature: float = 0.1
    max_tokens: int = 16384

    # Pipeline settings
    max_retries: int = 3
    context_lines: int = 40  # lines of previous LaTeX to pass as context

    # Output settings
    output_dir: Path = Path("./output")

    # LaTeX settings
    latex_engine: str = "pdflatex"
    compile_timeout: int = 60  # seconds

    # Preprocessing
    dpi: int = 300

    # Lean verification (env: NOTES2LATEX_LEAN_PROJECT_DIR, NOTES2LATEX_LEAN_TIMEOUT)
    # Lake project with Mathlib; found automatically unless set (see LEAN_PROJECT_CANDIDATES)
    lean_project_dir: Path | None = Field(default=None, validate_default=True)
    lean_timeout: int = 900  # seconds for one `lake env lean` run
    lean_workers: int = 0  # Lean processes at once; 0 = automatic (half the CPU cores, max 4)

    @field_validator("lean_project_dir")
    @classmethod
    def _locate_lean_project(cls, value: Path | None) -> Path:
        return value if value is not None else find_lean_project()


@lru_cache
def get_settings() -> Settings:
    """Singleton Settings instance loaded from environment."""
    return Settings()
