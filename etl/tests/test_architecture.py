"""The ETL reaches the webapp only over its HTTP API (ADR 0001): its own code never imports
the webapp, which its development environment installs for the Seam 2 tests alone."""

import ast
from pathlib import Path

ETL = Path(__file__).parents[1]


def test_the_etl_never_imports_the_webapp() -> None:
    sources = [*(ETL / "src").rglob("*.py"), *(ETL / "dags").rglob("*.py")]
    assert sources

    webapp_imports = {
        f"{source.relative_to(ETL)}: {module}"
        for source in sources
        for module in _imported_modules(source)
        if module == "job_scout" or module.startswith("job_scout.")
    }

    assert webapp_imports == set()


def _imported_modules(source: Path) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(ast.parse(source.read_text())):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            modules.append(node.module)
    return modules
