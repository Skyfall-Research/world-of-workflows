#!/usr/bin/env python3
"""
Generate state and action predictions from trajectories.

This script takes trajectories (with audit logs) and generates:
1. State predictions (predicting state changes from actions)
2. Action predictions (predicting next action from state changes)

Note: The core prediction logic is in WorldModelAgent.generate_state_predictions() 
and WorldModelAgent.generate_action_predictions()
"""
import argparse
import sys
import asyncio
from pathlib import Path
from dotenv import load_dotenv
from tqdm import tqdm

# Add src to path for wow imports
script_dir = Path(__file__).parent
project_root = script_dir.parent.parent.parent.parent
src_path = project_root / "src"
if str(src_path) not in sys.path:
    sys.path.insert(0, str(src_path))

# Add servicenow-mcp to path
servicenow_mcp_src = project_root / "submodules" / "servicenow-mcp" / "src"
if str(servicenow_mcp_src) not in sys.path:
    sys.path.insert(0, str(servicenow_mcp_src))

from wow.environment.agent import WorldModelAgent


def should_skip_prediction(trajectory_file: Path, prediction_file: Path) -> bool:
    """
    Check if prediction should be skipped because prediction file is newer than trajectory file.
    
    Args:
        trajectory_file: Path to the input trajectory file
        prediction_file: Path to the output prediction file
        
    Returns:
        True if prediction file exists and is newer than trajectory file, False otherwise
    """
    if not prediction_file.exists():
        return False
    
    if not trajectory_file.exists():
        return False
    
    try:
        traj_mtime = trajectory_file.stat().st_mtime
        pred_mtime = prediction_file.stat().st_mtime
        return pred_mtime >= traj_mtime
    except OSError:
        # If we can't read the timestamps, don't skip
        return False


async def main():
    parser = argparse.ArgumentParser(description="Generate state and action predictions")
    # Default to trajectories folder relative to project root
    default_input_dir = project_root / "src" / "wow" / "data_files" / "trajectories"
    parser.add_argument("--input-dir", type=str, default=str(default_input_dir), help=f"Input directory with trajectories (default: {default_input_dir})")
    parser.add_argument("--model", type=str, default="anthropic/claude-sonnet-4.5", help="Model to use (OpenRouter format or 'openai/' prefix for OpenAI API)")
    parser.add_argument("--max-k", type=int, default=None, help="Maximum k value to generate predictions for (default: trajectory length)")
    parser.add_argument("--subfolder", type=str, default=None, help="Process only a specific subfolder (e.g., 'manual', 'constraint', 'dep_graph')")
    parser.add_argument("--skip-existing", action="store_true", help="Skip predictions if output file already exists (regardless of timestamp)")
    parser.add_argument("--debug", action="store_true", help="Generate 1 prediction only for debugging purposes")
    parser.add_argument("--action-only", action="store_true", help="Generate only action predictions")
    parser.add_argument("--state-only", action="store_true", help="Generate only state predictions")
    args = parser.parse_args()
    
    load_dotenv()
    
    # Initialize agent (API selection is automatic based on model name prefix)
    agent = WorldModelAgent(model=args.model)
    input_dir = Path(args.input_dir)
    
    # Process all subdirectories in the trajectories folder
    if not input_dir.exists():
        print(f"Error: Input directory {input_dir} does not exist!")
        return
    
    # Filter subdirectories if --subfolder is specified
    all_subdirs = [d for d in input_dir.iterdir() if d.is_dir()]
    if args.subfolder:
        subdirs = [d for d in all_subdirs if d.name == args.subfolder]
        if not subdirs:
            print(f"Error: Subfolder '{args.subfolder}' not found in {input_dir}")
            print(f"Available subfolders: {[d.name for d in all_subdirs]}")
            return
    else:
        subdirs = all_subdirs    

    # Determine what to generate
    generate_actions = not args.state_only
    generate_states = not args.action_only

    for subdir in sorted(subdirs):
        subfolder_name = subdir.name
        print(f"\nProcessing subfolder: {subfolder_name}")
        
        # Create output directories for this subfolder
        action_preds_dir = Path("action_pred") / args.model / subfolder_name
        state_preds_dir = Path("state_pred") / args.model / subfolder_name
        if generate_actions:
            action_preds_dir.mkdir(parents=True, exist_ok=True)
        if generate_states:
            state_preds_dir.mkdir(parents=True, exist_ok=True)

        for traj in tqdm(list(subdir.glob("*.json")), desc=f"Processing {subfolder_name}"):
            action_output_file = action_preds_dir / traj.name
            state_output_file = state_preds_dir / traj.name
            
            # Generate action predictions
            if generate_actions:
                skip_action = False
                if args.skip_existing:
                    skip_action = action_output_file.exists()
                    skip_reason = "already exists" if skip_action else None
                else:
                    skip_action = should_skip_prediction(traj, action_output_file)
                    skip_reason = "already up-to-date" if skip_action else None
                
                if skip_action:
                    print(f"    Skipping action predictions ({skip_reason}): {action_output_file}")
                else:
                    try:
                        await agent.generate_action_predictions(
                            trajectory_file=traj,
                            output_file=action_output_file,
                            max_state_diffs=100, 
                            max_k=args.max_k
                        )
                        print(f"    Generated action predictions -> {action_output_file}")
                    except Exception as e:
                        print(f"    Error generating action predictions: {e}")
            
            # Generate state predictions
            if generate_states:
                skip_state = False
                if args.skip_existing:
                    skip_state = state_output_file.exists()
                    skip_reason = "already exists" if skip_state else None
                else:
                    skip_state = should_skip_prediction(traj, state_output_file)
                    skip_reason = "already up-to-date" if skip_state else None
                
                if skip_state:
                    print(f"    Skipping state predictions ({skip_reason}): {state_output_file}")
                else:
                    try:
                        await agent.generate_state_predictions(
                            trajectory_file=traj,
                            output_file=state_output_file,
                            max_k=args.max_k
                        )
                        print(f"    Generated state predictions -> {state_output_file}")
                    except Exception as e:
                        print(f"    Error generating state predictions: {e}")   

        if args.debug:
            break

if __name__ == "__main__":
    asyncio.run(main())