"""
Utility functions for normalizing enum/choice values in ServiceNow data.

Handles mappings between numeric choice values and their string labels
(e.g., "2" <-> "High" for priority fields).
"""

import json
from pathlib import Path
from typing import Dict, Set, Any, Optional
from collections import defaultdict

# Global caches for choice mappings
_value_to_labels: Dict[str, Set[str]] = defaultdict(set)
_label_to_values: Dict[str, Set[str]] = defaultdict(set)
_unique_value_to_label: Dict[str, str] = {}
_initialized = False


def _load_choice_mappings() -> None:
    """Load choice value/label mappings from choice_value_labels.json"""
    global _value_to_labels, _label_to_values, _unique_value_to_label, _initialized

    if _initialized:
        return

    choice_map_path = Path(__file__).parent.parent / "prompts" / "choice_value_labels.json"

    if not choice_map_path.exists():
        _initialized = True
        return

    with open(choice_map_path, "r") as f:
        choice_data = json.load(f)

    for table, fields in choice_data.items():
        for field, choices in fields.items():
            for val, label in choices.items():
                sval = str(val).strip()
                slabel = str(label).strip()
                _value_to_labels[sval].add(slabel)
                _label_to_values[slabel].add(sval)

    # Build unique mappings for quick normalization
    _unique_value_to_label = {
        val: next(iter(labels))
        for val, labels in _value_to_labels.items()
        if len(labels) == 1
    }

    _initialized = True


def normalize_value(val: Any) -> Any:
    """
    Normalize a parameter value for comparison.

    Args:
        val: Value to normalize (can be None, bool, int, float, str)

    Returns:
        Normalized value
    """
    if val is None:
        return None
    if isinstance(val, bool):
        return bool(val)
    if isinstance(val, (int, float)):
        return val
    return str(val).strip()


def expand_choice_value(val: Any) -> Set[Any]:
    """
    Return a set of normalized equivalents considering choice mappings.

    This allows flexible comparison where "2" matches "High" if they map to each other.

    Args:
        val: Value to expand

    Returns:
        Set of equivalent values including the original and all mapped alternatives
    """
    _load_choice_mappings()

    norm = normalize_value(val)
    if norm is None:
        return {None}

    s = str(norm).strip()
    equivalents = {norm, s}
    equivalents.update(_value_to_labels.get(s, set()))
    equivalents.update(_label_to_values.get(s, set()))
    return equivalents


def normalize_enums_recursive(obj: Any) -> Any:
    """
    Recursively normalize enum-like values to labels when mapping is unambiguous.

    This is useful for comparing prediction outputs where the model might use
    numeric values or labels inconsistently.

    Args:
        obj: Object to normalize (can be dict, list, or primitive)

    Returns:
        Normalized object with same structure
    """
    _load_choice_mappings()

    if isinstance(obj, dict):
        return {k: normalize_enums_recursive(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [normalize_enums_recursive(v) for v in obj]
    if isinstance(obj, (str, int, float)):
        sval = str(obj).strip()
        if sval in _unique_value_to_label:
            return _unique_value_to_label[sval]
    return obj
