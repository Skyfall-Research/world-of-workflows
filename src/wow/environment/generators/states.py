import json
from pathlib import Path
from typing import List, Dict, Any
from datetime import datetime
from tqdm import tqdm


def _extract_action_calls(mcp_data: Dict) -> List:
    """Extract ActionCall objects from task MCP data"""
    from ..agent import ActionCall

    action_calls = []

    for mcp_call in mcp_data.get("mcp_calls", []):
        action = mcp_call.get("action", {})
        tool_name = action.get("tool_name")
        parameters = action.get("parameters", {})

        if tool_name:
            action_calls.append(ActionCall(
                tool_name=tool_name,
                parameters=parameters
            ))

    return action_calls


async def generate_task_state_predictions(
    task,
    task_name: str,
    agent,
    output_file: Path = None,
    custom_schema_path: str = None
):
    """
    Run a task and generate state predictions.

    Args:
        task: Task instance to run
        task_name: Name of the task
        agent: WorldModelAgent instance
        output_file: Output file path. If None, auto-generates
        custom_schema_path: Optional path to custom schemas directory
    """
    task_result = task.run()

    if not task_result or not task_result.get("success"):
        return {
            "task_name": task_name,
            "success": False,
            "error": "Task execution failed",
            "mcp_data": task_result.get("mcp_data", {}) if task_result else {}
        }

    mcp_data = task_result.get("mcp_data", {})
    action_calls = _extract_action_calls(mcp_data)

    if not action_calls:
        return {
            "task_name": task_name,
            "success": False,
            "error": "No action calls found",
            "mcp_data": mcp_data
        }

    actions_dict = []
    for action_call in action_calls:
        actions_dict.append({
            "tool_name": action_call.tool_name,
            "parameters": action_call.parameters
        })

    if custom_schema_path:
        predicted_states, _ = await agent.predict_states_custom(actions_dict, task_name, custom_schema_path)
    else:
        predicted_states, _ = await agent.predict_states(actions=actions_dict)

    predicted_states_dict = []
    for state in predicted_states:
        predicted_states_dict.append(state.model_dump(mode='json'))

    results = {
        "task_name": task_name,
        "success": True,
        "action_calls": [action.model_dump(mode='json') for action in action_calls],
        "predicted_states": predicted_states_dict,
        "mcp_data": mcp_data,
        "num_actions": len(action_calls),
        "num_predictions": len(predicted_states)
    }

    if output_file:
        with open(output_file, "w") as f:
            json.dump(results, f, indent=2)

    return results


async def generate_state_predictions(
    agent,
    trajectories_dir: Path,
    output_dir: Path,
    custom_schema_path: Path = None
) -> Dict[str, Any]:
    """
    Generate state predictions for all trajectory files.

    Args:
        agent: WorldModelAgent instance
        trajectories_dir: Directory containing trajectory files
        output_dir: Directory to save prediction results
        custom_schema_path: Optional path to custom schemas directory

    Returns:
        Dictionary with generation results and statistics
    """
    from ..utils.trajectory import extract_actions_from_trajectory

    # Load all trajectory files
    trajectory_files = sorted(trajectories_dir.rglob("*.json"))

    regular_pred_dir = output_dir / "state_preds_regular"
    custom_pred_dir = output_dir / "state_preds_custom"
    regular_pred_dir.mkdir(parents=True, exist_ok=True)
    if custom_schema_path:
        custom_pred_dir.mkdir(parents=True, exist_ok=True)

    regular_success = 0
    custom_success = 0
    total_cost = 0

    for traj_file in tqdm(trajectory_files, desc=f"State Predictions - total cost: {total_cost}"):
        task_name = traj_file.stem

        with open(traj_file, "r") as f:
            trajectory = json.load(f)

        actions = extract_actions_from_trajectory(trajectory)
        if not actions:
            continue

        # Regular schema prediction
        try:
            predicted_states, usage = await agent.predict_states(actions)
        except Exception as e:
            print(f"Error predicting states for {task_name}: {e}")
            continue
        total_cost += getattr(usage, 'cost', 0)
        pred_file = regular_pred_dir / f"{task_name}.json"
        pred_data = {
            "task_name": task_name,
            "custom_schema_used": False,
            "num_actions": len(actions),
            "actions": actions,
            "predicted_states": [state.model_dump(mode='json') for state in predicted_states],
            "num_predictions": len(predicted_states)
        }
        with open(pred_file, "w") as f:
            json.dump(pred_data, f, indent=2)
        regular_success += 1

        # Custom schema prediction
        if custom_schema_path:
            task_schema_file = custom_schema_path / f"{task_name.lower()}.json"
            if task_schema_file.exists():
                try:
                    predicted_states_custom, usage = await agent.predict_states_custom(
                        actions,
                        task=task_name,
                        custom_schema_path=str(custom_schema_path)
                    )
                except Exception as e:
                    print(f"Error predicting states for {task_name}: {e}")
                    continue
                total_cost += getattr(usage, 'cost', 0)
                pred_file = custom_pred_dir / f"{task_name}.json"
                pred_data = {
                    "task_name": task_name,
                    "custom_schema_used": True,
                    "custom_schema_path": str(custom_schema_path),
                    "num_actions": len(actions),
                    "actions": actions,
                    "predicted_states": [state.model_dump(mode='json') for state in predicted_states_custom],
                    "num_predictions": len(predicted_states_custom)
                }
                with open(pred_file, "w") as f:
                    json.dump(pred_data, f, indent=2)
                custom_success += 1

    return {
        "regular_pred_dir": str(regular_pred_dir),
        "custom_pred_dir": str(custom_pred_dir) if custom_schema_path else None,
        "regular_success": regular_success,
        "custom_success": custom_success,
        "total_trajectories": len(trajectory_files)
    }
