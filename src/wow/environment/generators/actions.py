import json
import time
from pathlib import Path
from typing import List, Dict, Any
from datetime import datetime
from tqdm import tqdm


def estimate_tokens(text: str) -> int:
    """
    Estimate token count from text.
    Rough approximation: ~4 characters per token for English text.
    For JSON/structured data, this is a conservative estimate.
    """
    if isinstance(text, (dict, list)):
        text = json.dumps(text)
    return len(str(text)) // 4


def truncate_state_diffs_for_token_limit(state_diffs: List[Dict], max_tokens: int = 200000) -> List[Dict]:
    """
    Truncate state diffs list to stay within token limit.
    Estimates tokens for the base prompt + state diffs.
    """
    # Estimate base prompt size (template + schemas + tools)
    # Base prompt includes: template (~20k chars), tool specs (~100k+ chars), table schemas (varies)
    # The actual base prompt can be 200k+ tokens, so we need to be very conservative
    # Reserve most of the token budget for the base prompt, leaving minimal room for state diffs
    base_prompt_estimate = max_tokens - 10000  # Reserve only 10k tokens for state diffs, rest for base prompt
    
    available_tokens = max_tokens - base_prompt_estimate
    if available_tokens <= 0:
        # If base prompt already exceeds limit, return empty
        return []
    
    truncated = []
    current_tokens = 0
    
    for state_diff in state_diffs:
        state_tokens = estimate_tokens(state_diff)
        # Add some overhead for formatting in prompt
        state_tokens_with_overhead = state_tokens + 300
        
        if current_tokens + state_tokens_with_overhead > available_tokens:
            break
        
        truncated.append(state_diff)
        current_tokens += state_tokens_with_overhead
    
    return truncated


# Import shared utility function
from ..agent import convert_audits_to_state_diff


def _extract_state_diffs_from_trajectory(trajectory: List[Dict], max_state_diffs: int = 100) -> List[Dict]:
    """Extract state diffs from trajectory data"""
    state_diffs = []
    for step in trajectory:
        state_diff = None

        if "state_diff" in step:
            try:
                if isinstance(step["state_diff"], str):
                    state_diff = json.loads(step["state_diff"])
                else:
                    state_diff = step["state_diff"]
            except (json.JSONDecodeError, TypeError):
                continue

        elif "ground_truth_state" in step:
            try:
                if isinstance(step["ground_truth_state"], str):
                    state_diff = json.loads(step["ground_truth_state"])
                else:
                    state_diff = step["ground_truth_state"]
            except (json.JSONDecodeError, TypeError):
                continue

        elif "audits" in step and step["audits"]:
            try:
                state_diff = convert_audits_to_state_diff(step["audits"])
            except Exception:
                continue

        if state_diff:
            state_diffs.append(state_diff)

    if len(state_diffs) > max_state_diffs:
        state_diffs = state_diffs[:max_state_diffs]

    return state_diffs


async def generate_action_predictions(
    trajectory_file: Path,
    agent,
    output_file: Path = None,
    custom_schema_path: str = None,
    max_state_diffs: int = 100,
    max_tokens: int = 200000,
    max_k: int = None
):
    """
    Generate action predictions for a single trajectory.

    Args:
        trajectory_file: Path to trajectory JSON file
        agent: WorldModelAgent instance
        output_file: Output file path. If None, auto-generates based on trajectory file
        custom_schema_path: Optional path to custom schemas directory
        max_state_diffs: Maximum number of state diffs to process (before token truncation)
        max_tokens: Maximum tokens for prompts (default: 200000)
        max_k: Maximum number of steps (MCP calls) to process from trajectory
    """
    with open(trajectory_file, "r") as f:
        trajectory = json.load(f)

    # Limit trajectory to first max_k steps if specified
    if max_k:
        trajectory = trajectory[:max_k]

    task_name = trajectory_file.stem
    state_diffs = _extract_state_diffs_from_trajectory(trajectory, max_state_diffs)
    
    # Truncate state diffs to stay within token limit
    original_count = len(state_diffs)
    state_diffs = truncate_state_diffs_for_token_limit(state_diffs, max_tokens)
    if len(state_diffs) < original_count:
        print(f"  Truncated from {original_count} to {len(state_diffs)} state diffs to stay under {max_tokens} tokens")

    if not state_diffs:
        return None

    start_time = time.time()

    if custom_schema_path and task_name:
        predicted_actions, usage = await agent.predict_actions_custom(state_diffs, task_name, custom_schema_path)
    else:
        # Pass only the relevant portion of trajectory (matching state_diffs) to extract tables from audits
        # Limit trajectory to match the number of state_diffs we're processing
        trajectory_subset = trajectory[:len(state_diffs)] if trajectory else None
        predicted_actions, usage = await agent.predict_actions(state_diffs, task_name, trajectory=trajectory_subset)

    end_time = time.time()

    results = {
        "trajectory_file": trajectory_file.name,
        "task_name": task_name,
        "total_steps": len(trajectory),
        "valid_state_diffs": len(state_diffs),
        "predicted_actions": len(predicted_actions),
        "processing_time_seconds": end_time - start_time,
        "predictions": [action.model_dump() for action in predicted_actions]
    }

    if output_file is None:
        output_dir = Path(__file__).parent.parent.parent / "action_predictions_results"
        output_dir.mkdir(exist_ok=True)
        output_file = output_dir / f"{trajectory_file.stem}_action_predictions.json"

    # Ensure output directory exists
    output_file.parent.mkdir(parents=True, exist_ok=True)
    
    with open(output_file, "w") as f:
        json.dump(results, f, indent=2)

    # Add output_file to results for caller convenience
    results["output_file"] = str(output_file)

    return results, usage


async def generate_action_predictions_batch(
    agent,
    trajectories_dir: Path,
    output_dir: Path,
    custom_schema_path: Path = None,
    max_state_diffs: int = 20
) -> Dict[str, Any]:
    """
    Generate action predictions for all trajectory files.

    Args:
        agent: WorldModelAgent instance
        trajectories_dir: Directory containing trajectory files
        output_dir: Directory to save prediction results
        custom_schema_path: Optional path to custom schemas directory
        max_state_diffs: Maximum number of state diffs per trajectory

    Returns:
        Dictionary with generation results and statistics
    """
    from ..utils.trajectory import extract_states_from_trajectory

    # Load all trajectory files
    trajectory_files = sorted(trajectories_dir.rglob("*.json"))

    regular_pred_dir = output_dir / "action_preds_regular"
    custom_pred_dir = output_dir / "action_preds_custom"
    regular_pred_dir.mkdir(parents=True, exist_ok=True)
    if custom_schema_path:
        custom_pred_dir.mkdir(parents=True, exist_ok=True)

    regular_success = 0
    custom_success = 0
    total_cost = 0

    for traj_file in tqdm(trajectory_files, desc=f"Action Predictions - total cost: {total_cost}"):
        task_name = traj_file.stem

        with open(traj_file, "r") as f:
            trajectory = json.load(f)

        states = extract_states_from_trajectory(trajectory)
        if not states:
            continue

        states = states[:max_state_diffs]

        # Regular schema prediction
        try:
            predicted_actions, usage = await agent.predict_actions(states, task=task_name)
        except Exception as e:
            print(f"Error predicting actions for {task_name}: {e}")
            continue
        total_cost += getattr(usage, 'cost', 0)
        pred_file = regular_pred_dir / f"{task_name}_action_predictions.json"
        pred_data = {
            "task_name": task_name,
            "custom_schema_used": False,
            "num_states": len(states),
            "predictions": [action.model_dump(mode='json') for action in predicted_actions],
            "num_predictions": len(predicted_actions)
        }
        with open(pred_file, "w") as f:
            json.dump(pred_data, f, indent=2)
        regular_success += 1

        # Custom schema prediction
        if custom_schema_path:
            task_schema_file = custom_schema_path / f"{task_name.lower()}.json"
            if task_schema_file.exists():
                try:
                    predicted_actions_custom, usage = await agent.predict_actions_custom(
                        states,
                        task=task_name,
                        custom_schema_path=str(custom_schema_path)
                    )
                except Exception as e:
                    print(f"Error predicting actions for {task_name}: {e}")
                    continue
                total_cost += getattr(usage, 'cost', 0)
                pred_file = custom_pred_dir / f"{task_name}_action_predictions.json"
                pred_data = {
                    "task_name": task_name,
                    "custom_schema_used": True,
                    "custom_schema_path": str(custom_schema_path),
                    "num_states": len(states),
                    "predictions": [action.model_dump(mode='json') for action in predicted_actions_custom],
                    "num_predictions": len(predicted_actions_custom)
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
