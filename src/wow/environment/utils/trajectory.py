"""
Utility functions for extracting data from trajectory files.
"""

from typing import List, Dict, Any
from pathlib import Path


def extract_actions_from_trajectory(trajectory: List[Dict]) -> List[Dict]:
    """
    Extract actions from trajectory steps.

    Handles both formats:
    - Old format: {"action": {"tool_name": ..., "parameters": ...}}
    - New format: {"tool_name": ..., "parameters": ...} (top-level)

    Args:
        trajectory: List of trajectory step dictionaries

    Returns:
        List of action dictionaries with 'tool_name' and 'parameters'
    """
    actions = []
    for step in trajectory:
        # Handle new format (tool_name at top level)
        if "tool_name" in step:
            actions.append({
                "tool_name": step.get("tool_name", ""),
                "parameters": step.get("parameters", {})
            })
        # Handle old format (nested under 'action')
        elif "action" in step and step["action"]:
            actions.append({
                "tool_name": step["action"].get("tool_name", ""),
                "parameters": step["action"].get("parameters", {})
            })
    return actions


def extract_states_from_trajectory(trajectory: List[Dict]) -> List[Dict]:
    """
    Extract ground truth states from trajectory steps as state diffs.

    Returns a list of state_diff dictionaries with 'audits' key,
    matching the format expected by agent.predict_actions.

    Args:
        trajectory: List of trajectory step dictionaries

    Returns:
        List of state_diff dictionaries
    """
    states = []
    for step in trajectory:
        if "audits" in step and step["audits"]:
            # Wrap audits in a state_diff dict as expected by the agent
            states.append({"audits": step["audits"]})
    return states


def get_trajectory_file_for_prediction(
    pred_file_path: Path,
    trajectories_dir: Path,
    is_action_prediction: bool = False
) -> Path:
    """
    Get the corresponding trajectory file for a prediction file.

    Handles nested directory structures (manual/, constraint/, dep_graph/).

    Args:
        pred_file_path: Path to prediction file
        trajectories_dir: Base directory containing trajectory files
        is_action_prediction: If True, removes '_action_predictions' suffix

    Returns:
        Path to corresponding trajectory file
    """
    pred_path = Path(pred_file_path)
    subdir = pred_path.parent.name  # e.g., 'manual', 'constraint', 'dep_graph'
    traj_name = pred_path.name

    # For action predictions, remove '_action_predictions' suffix
    if is_action_prediction and "_action_predictions" in traj_name:
        traj_name = traj_name.replace("_action_predictions", "")

    # Check if subdir is a known nested directory
    if subdir in ['manual', 'constraint', 'dep_graph']:
        return Path(trajectories_dir) / subdir / traj_name
    else:
        return Path(trajectories_dir) / traj_name
