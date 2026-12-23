"""
Format a single PE-Microsim result row in TAXSIM-35's labeled-section
text output (idtl=5). Reads values from the result DataFrame row plus
the input row; does not run a fresh Simulation. Mirrors the legacy
output from `generate_text_description_output` so the cli stdin/stdout
flow can emit idtl=5 output without falling back to per-row Simulation.
"""

import re
from numbers import Integral
from typing import Mapping

from .utils import (
    load_variable_mappings,
    get_state_label,
    validate_state_number,
)


# Layout constants — match legacy generate_text_description_output for
# bit-identical output formatting.
_LEFT_MARGIN = 4
_LABEL_INDENT = 4
_LABEL_WIDTH = 45
_VALUE_WIDTH = 15
_SECOND_VALUE_WIDTH = 12
_GROUP_MARGIN = _LEFT_MARGIN
_INTEGER_TEXT = re.compile(r"^[+-]?\d+$")


def _exact_integer_id(value):
    """Return an exact decimal string for integral or integer-text record IDs."""
    if isinstance(value, Integral) and not isinstance(value, bool):
        return str(int(value))
    if isinstance(value, str):
        stripped = value.strip()
        if _INTEGER_TEXT.fullmatch(stripped):
            return str(int(stripped))
    return None


def _format_value(value):
    """Match legacy `f'{value:>8.1f}'` for numeric, str otherwise."""
    if isinstance(value, (int, float)):
        return f"{value:>8.1f}"
    return str(value)


def _format_label_line(desc: str, formatted_value: str) -> str:
    """Indent + label + right-justified value column."""
    indent = _LEFT_MARGIN + _LABEL_INDENT
    return f"{' ' * indent}{desc:<{_LABEL_WIDTH}}{formatted_value:>{_VALUE_WIDTH}}"


def _input_data_section(input_row: Mapping, state_label: str) -> list:
    """Render the 'Input Data:' section from the original TAXSIM input."""
    mappings = load_variable_mappings()["taxsim_input_definition"]
    lines = ["", "   Input Data:"]
    indent = _LEFT_MARGIN + _LABEL_INDENT

    for mapping in mappings:
        field, config = next(iter(mapping.items()))
        if field not in input_row:
            # If the field is in the mapping but not the input row, skip
            # — matches the legacy code's behavior of zero-filling only
            # for the explicit fall-through path (currently dead code).
            continue
        value = input_row[field]
        name = config["name"]
        pair = config.get("pair")
        if field == "taxsimid":
            exact_id = _exact_integer_id(value)
            if exact_id is not None:
                lines.append(_format_label_line(name, f"{exact_id}.00"))
                continue
        if pair and pair in input_row:
            pair_value = input_row[pair]
            line = (
                f"{' ' * indent}{name:<{_LABEL_WIDTH}}"
                f"{float(value):>{_VALUE_WIDTH}.2f}"
                f"{float(pair_value):>{_SECOND_VALUE_WIDTH}.2f}"
            )
            lines.append(line)
        elif field == "state":
            lines.append(
                f"{' ' * indent}{name:<{_LABEL_WIDTH}}"
                f"{float(value):>{_VALUE_WIDTH}.2f} {state_label}"
            )
        else:
            try:
                fv = float(value)
                lines.append(
                    f"{' ' * indent}{name:<{_LABEL_WIDTH}}{fv:>{_VALUE_WIDTH}.2f}"
                )
            except (TypeError, ValueError):
                lines.append(
                    f"{' ' * indent}{name:<{_LABEL_WIDTH}}{str(value):>{_VALUE_WIDTH}}"
                )
    return lines


def full_text_groups(mappings, year: int):
    """Yield each report section and its configured output labels in order."""
    groups = {}
    group_orders = {}
    for var_name, var_info in mappings.items():
        if not (
            "full_text_group" in var_info
            and "text_description" in var_info
            and var_info.get("implemented") is True
            and year in var_info.get("full_text_years", (year,))
            and any(item.get("full_text") == 5 for item in var_info.get("idtl", []))
        ):
            continue
        placements = [var_info]
        if "full_text_alias" in var_info:
            placements.append(var_info["full_text_alias"])
        for placement in placements:
            group = placement["full_text_group"]
            group_orders[group] = placement.get("group_order", 999)
            groups.setdefault(group, []).append(
                (placement["text_description"], var_name, var_info)
            )

    for group in sorted(groups, key=group_orders.__getitem__):
        yield group, sorted(groups[group], key=lambda item: item[0])


def _grouped_output_sections(result_row: Mapping, year: int, state: int) -> list:
    """Render the configured output sections using the Microsim result row."""
    pe_to_taxsim = load_variable_mappings()["policyengine_to_taxsim"]
    lines = []
    for group_name, variables in full_text_groups(pe_to_taxsim, year):
        lines.append(f"{' ' * _GROUP_MARGIN}{group_name}:")
        for desc, var_name, _info in variables:
            if var_name == "taxsimid":
                value = result_row.get("taxsimid", 0)
                exact_id = _exact_integer_id(value)
                if exact_id is not None:
                    value = f"{exact_id}.0"
            elif var_name == "year":
                value = year
            elif var_name == "state":
                value = f"{state}{' ' * _LEFT_MARGIN}{get_state_label(state)}"
            else:
                # Result DataFrame already has all v-columns from the
                # output_mapper. NaN → 0.0.
                raw = result_row.get(var_name, 0)
                try:
                    value = float(raw) if raw is not None else 0.0
                except (TypeError, ValueError):
                    value = raw

            formatted_value = _format_value(value)
            for desc_line in desc.split("\n"):
                lines.append(_format_label_line(desc_line, formatted_value))
        lines.append("")
    return lines


def format_row(input_row: Mapping, result_row: Mapping) -> str:
    """Format a single record's full TAXSIM idtl=5 output."""
    year = int(float(input_row.get("year", result_row.get("year", 0))))
    state = validate_state_number(input_row.get("state", result_row.get("state")))

    lines = _input_data_section(input_row, get_state_label(state))
    lines.append("")
    lines.extend(_grouped_output_sections(result_row, year, state))
    return "\n".join(lines)
