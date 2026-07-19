#!/usr/bin/env python3
"""Update DietPi config files from a YAML file with optional .env values."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Optional

try:
    import yaml
except ImportError:  # pragma: no cover
    print("Missing dependency: PyYAML. Install with: python3 -m pip install pyyaml", file=sys.stderr)
    sys.exit(2)


ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Update dietpi.txt and dietpi-wifi.txt style files from YAML."
    )
    parser.add_argument("config", type=Path, help="YAML config file")
    parser.add_argument("boot_dir", type=Path, help="Mounted DietPi boot directory")
    parser.add_argument("--env", type=Path, default=None, help="Optional .env file")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print changes without writing files",
    )
    return parser.parse_args()


def load_env(path: Optional[Path]) -> dict[str, Any]:
    if path is None:
        return {}

    if not path.is_file():
        raise ValueError(f".env file does not exist: {path}")

    values: dict[str, Any] = {}
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise ValueError(f"Invalid .env line {line_number}: expected KEY=value")

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"Invalid .env key on line {line_number}: {key}")
        values[key] = parse_env_value(value)

    return values


def parse_env_value(value: str) -> Any:
    if is_quoted(value):
        return strip_optional_quotes(value)
    if re.fullmatch(r"[+-]?\d+", value):
        return int(value)
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|[+-]?\d+[eE][+-]?\d+", value):
        return float(value)
    return value


def is_quoted(value: str) -> bool:
    return len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}


def strip_optional_quotes(value: str) -> str:
    if is_quoted(value):
        return value[1:-1]
    return value


def load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ValueError(f"YAML config file does not exist: {path}")

    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file)

    if not isinstance(data, dict):
        raise ValueError("YAML root must be a mapping")
    if not isinstance(data.get("files"), list):
        raise ValueError("YAML must contain a 'files' list")

    return data


def resolve_env_refs(value: Any, env_values: dict[str, Any]) -> Any:
    if not isinstance(value, str):
        return value

    whole_ref = re.fullmatch(ENV_REF_RE, value)
    if whole_ref:
        key = whole_ref.group(1)
        if key not in env_values:
            raise ValueError(f"Missing .env value for ${{{key}}}")
        return env_values[key]

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in env_values:
            raise ValueError(f"Missing .env value for ${{{key}}}")
        return str(env_values[key])

    return ENV_REF_RE.sub(replace, value)


def format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if value is None:
        return "''"

    text = str(value)
    return "'" + text.replace("'", "'\\''") + "'"


def update_assignment(content: str, variable_name: str, value: Any) -> tuple[str, int]:
    escaped_name = re.escape(variable_name)
    pattern = re.compile(rf"^(?P<prefix>\s*{escaped_name}\s*=)(?P<value>.*)$", re.MULTILINE)

    def replace(match: re.Match[str]) -> str:
        return match.group("prefix") + format_value(value)

    updated, count = pattern.subn(replace, content)
    return updated, count


def validate_file_config(file_config: Any, index: int) -> dict[str, Any]:
    if not isinstance(file_config, dict):
        raise ValueError(f"files[{index}] must be a mapping")
    if not isinstance(file_config.get("file_name"), str) or not file_config["file_name"]:
        raise ValueError(f"files[{index}].file_name must be a non-empty string")
    if not isinstance(file_config.get("variables"), list):
        raise ValueError(f"files[{index}].variables must be a list")
    return file_config


def validate_variable(variable: Any, file_index: int, variable_index: int) -> dict[str, Any]:
    if not isinstance(variable, dict):
        raise ValueError(f"files[{file_index}].variables[{variable_index}] must be a mapping")
    if not isinstance(variable.get("name"), str) or not variable["name"]:
        raise ValueError(
            f"files[{file_index}].variables[{variable_index}].name must be a non-empty string"
        )
    if "value" not in variable:
        raise ValueError(f"files[{file_index}].variables[{variable_index}].value is required")
    return variable


def run(config_path: Path, boot_dir: Path, env_path: Optional[Path], dry_run: bool) -> int:
    if not boot_dir.is_dir():
        raise ValueError(f"Boot directory does not exist: {boot_dir}")

    config = load_yaml(config_path)
    env_values = load_env(env_path)
    changed_files = 0

    for file_index, raw_file_config in enumerate(config["files"]):
        file_config = validate_file_config(raw_file_config, file_index)
        target_path = boot_dir / file_config["file_name"]

        if not target_path.is_file():
            raise ValueError(f"Target file does not exist: {target_path}")

        original = target_path.read_text(encoding="utf-8")
        updated = original

        for variable_index, raw_variable in enumerate(file_config["variables"]):
            variable = validate_variable(raw_variable, file_index, variable_index)
            variable_value = resolve_env_refs(variable["value"], env_values)
            updated, count = update_assignment(updated, variable["name"], variable_value)

            if count == 0:
                raise ValueError(f"Variable '{variable['name']}' not found in {target_path}")
            if count > 1:
                raise ValueError(f"Variable '{variable['name']}' matched {count} lines in {target_path}")

            print(f"{target_path}: {variable['name']}={format_value(variable_value)}")

        if updated != original:
            changed_files += 1
            if not dry_run:
                target_path.write_text(updated, encoding="utf-8")

    if dry_run:
        print(f"Dry run complete. Files that would change: {changed_files}")
    else:
        print(f"Updated files: {changed_files}")

    return 0


def main() -> int:
    args = parse_args()
    try:
        return run(args.config, args.boot_dir, args.env, args.dry_run)
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
