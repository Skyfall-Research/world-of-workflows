#!/usr/bin/env python3
"""
Run StatePredictionEvaluator and ActionPredictionEvaluator on workflows.

This script evaluates predictions for workflows in a specified directory.
"""

import json
import argparse
import sys
import re
from pathlib import Path
from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple
import numpy as np
from tqdm import tqdm
from collections import defaultdict

# Add servicenow-mcp submodule to Python path
script_dir = Path(__file__).parent
# Go up from: src/wow/environment/sampling -> src/wow/environment -> src/wow -> src -> project_root
project_root = script_dir.parent.parent.parent.parent
servicenow_mcp_src = project_root / "submodules" / "servicenow-mcp" / "src"
if str(servicenow_mcp_src) not in sys.path:
    sys.path.insert(0, str(servicenow_mcp_src))

# Add src to path for wow imports
src_path = project_root / "src"
if str(src_path) not in sys.path:
    sys.path.insert(0, str(src_path))

from wow.environment.evaluation import (
    StatePredictionEvaluator, 
    ActionPredictionEvaluator
)

# Load choice value/label mappings to normalize enum comparisons (e.g., 2 vs "High").
choice_map_path = (
    project_root
    / "src"
    / "wow"
    / "environment"
    / "prompts"
    / "choice_value_labels.json"
)

value_to_labels: Dict[str, set] = defaultdict(set)
label_to_values: Dict[str, set] = defaultdict(set)
if choice_map_path.exists():
    with open(choice_map_path, "r") as f:
        _choice_data = json.load(f)
    for _table, _fields in _choice_data.items():
        for _field, _choices in _fields.items():
            for _val, _label in _choices.items():
                sval = str(_val).strip()
                slabel = str(_label).strip()
                value_to_labels[sval].add(slabel)
                label_to_values[slabel].add(sval)

# If a numeric/choice value maps to exactly one label, store for quick replacement.
unique_value_to_label = {
    val: next(iter(labels)) for val, labels in value_to_labels.items() if len(labels) == 1
}


def evaluate_state_predictions_per_file(
    evaluator: StatePredictionEvaluator,
    model_name: str,
    base_dir: Path,
    k: int,
    output_dir: Path,
    state_pred_dir: Optional[Path] = None,
    trajectories_dir: Optional[Path] = None
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Evaluate state predictions per file, tracking accuracy per step position.
    
    For each trajectory, evaluates steps 1 to n and puts accuracy in step buckets.
    After all trajectories, computes average accuracy per bucket for steps 1 to k.
    """
    if state_pred_dir is None:
        state_pred_dir = base_dir / "src" / "wow" / "data_files" / "state_preds" / model_name
    
    if trajectories_dir is None:
        trajectories_dir = base_dir / "src" / "wow" / "data_files" / "trajectories"
    
    if not state_pred_dir.exists():
        print(f"❌ State prediction directory not found: {state_pred_dir}")
        return {}, {
            'error': f"Directory not found: {state_pred_dir}",
            'success': False
        }
    
    # Find all prediction files (no _k{} naming convention)
    all_prediction_files = list(state_pred_dir.glob("*.json"))
    prediction_files = []
    
    # Filter files by checking k value in file content
    for pred_file in all_prediction_files:
        try:
            with open(pred_file, 'r') as f:
                pred_data = json.load(f)
            
            # Get k value from prediction_info
            file_k = pred_data.get('prediction_info', {}).get('k', 0)
            if file_k >= k:
                prediction_files.append((pred_file, file_k, pred_data))
        except Exception:
            # Skip files that can't be parsed
            continue
    
    if not prediction_files:
        return {}, {
            'error': f'No prediction files found with k>={k}',
            'success': False
        }
    
    # Buckets for step positions: step 1, step 2, ..., step k
    # Each bucket stores: full_match (bool), partial_iou (float)
    step_buckets = {
        i: {'full_matches': [], 'partial_ious': []} 
        for i in range(1, k + 1)
    }
    
    results_per_file = {}
    
    print(f"\n📊 Evaluating state predictions with k={k}...")
    for pred_file, file_k, pred_data in tqdm(prediction_files, desc=f"Evaluating trajectories"):
        try:
            # Normalize enum-like values in predictions to labels when mapping is unambiguous.
            def _normalize_enums(obj):
                if isinstance(obj, dict):
                    return {k: _normalize_enums(v) for k, v in obj.items()}
                if isinstance(obj, list):
                    return [_normalize_enums(v) for v in obj]
                if isinstance(obj, (str, int, float)):
                    sval = str(obj).strip()
                    if sval in unique_value_to_label:
                        return unique_value_to_label[sval]
                return obj

            pred_data = _normalize_enums(pred_data)

            # Get trajectory filename from prediction_info or derive from prediction filename
            traj_filename = pred_data.get('prediction_info', {}).get('trajectory_file', '')
            if traj_filename:
                # Extract just the filename if it's a full path
                traj_filename = Path(traj_filename).name
            else:
                # Fallback: use prediction filename (remove .json extension)
                traj_filename = pred_file.stem + '.json'
            
            traj_file = trajectories_dir / traj_filename
            
            if not traj_file.exists():
                continue
            
            with open(traj_file, 'r') as tf:
                traj_data = json.load(tf)

            traj_data = _normalize_enums(traj_data)
            
            # Evaluate all steps up to k (or trajectory length, whichever is smaller)
            eval_result = evaluator._evaluate_single(pred_data, traj_data, k)
            if eval_result:
                # Use prediction filename as base (without .json extension)
                base_filename = pred_file.stem
                
                full_rollout_acc = eval_result.get('full_rollout_acc', [])
                partial_rollout_acc = eval_result.get('partial_rollout_acc', [])
                
                # Put accuracy for each step i into bucket i
                for step_idx in range(len(full_rollout_acc)):
                    step_position = step_idx + 1  # Step positions are 1-indexed
                    if step_position <= k:
                        step_buckets[step_position]['full_matches'].append(full_rollout_acc[step_idx])
                        step_buckets[step_position]['partial_ious'].append(partial_rollout_acc[step_idx])
                
                # Store per-file results
                if base_filename not in results_per_file:
                    results_per_file[base_filename] = {}
                
                eval_result['k'] = k
                eval_result['prediction_file'] = str(pred_file.name)
                eval_result['trajectory_file'] = traj_filename
                
                results_per_file[base_filename] = eval_result
                
        except Exception as e:
            print(f"⚠️ Warning: Error evaluating {pred_file}: {e}")
            continue
    
    # Save per-file results
    state_results_dir = output_dir / "state_predictions"
    state_results_dir.mkdir(exist_ok=True)
    
    for filename, file_result in results_per_file.items():
        file_output = state_results_dir / f"{filename}_state_evaluation.json"
        with open(file_output, 'w') as f:
            json.dump({
                'filename': filename,
                'model': model_name,
                'timestamp': datetime.now().isoformat(),
                'evaluation': file_result
            }, f, indent=2)
    
    # Compute average accuracy per bucket for steps 1 to k
    step_accuracy_summary = {}
    for step_position in range(1, k + 1):
        bucket = step_buckets[step_position]
        full_matches = bucket['full_matches']
        partial_ious = bucket['partial_ious']
        
        if full_matches:
            avg_full_match_rate = np.mean(full_matches)
            avg_partial_iou = np.mean(partial_ious)
            num_samples = len(full_matches)
        else:
            avg_full_match_rate = 0.0
            avg_partial_iou = 0.0
            num_samples = 0
        
        step_accuracy_summary[f'step_{step_position}'] = {
            'avg_full_match_rate': float(avg_full_match_rate),
            'avg_partial_iou': float(avg_partial_iou),
            'num_samples': num_samples
        }
    
    # Create summary
    summary = {
        'model': model_name,
        'evaluation_type': 'state_prediction',
        'timestamp': datetime.now().isoformat(),
        'success': True,
        'k': k,
        'step_accuracy': step_accuracy_summary,
        'num_files': len(results_per_file)
    }
    
    return results_per_file, summary


def evaluate_action_predictions_per_file(
    evaluator: ActionPredictionEvaluator,
    model_name: str,
    base_dir: Path,
    output_dir: Path,
    action_pred_dir: Optional[Path] = None,
    trajectories_dir: Optional[Path] = None
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Evaluate action predictions per file and return per-file results and summary"""
    if action_pred_dir is None:
        action_pred_dir = base_dir / "src" / "wow" / "data_files" / "action_preds" / model_name
    
    if trajectories_dir is None:
        trajectories_dir = base_dir / "src" / "wow" / "data_files" / "trajectories"
    
    if not action_pred_dir.exists():
        print(f"❌ Action prediction directory not found: {action_pred_dir}")
        return {}, {
            'error': f"Directory not found: {action_pred_dir}",
            'success': False
        }
    
    prediction_files = [f for f in action_pred_dir.glob("*.json") if not f.name.endswith("_summary.json")]
    results_per_file = {}
    
    def normalize_param_value(val):
        """Normalize parameter value for comparison"""
        if val is None:
            return None
        if isinstance(val, bool):
            return bool(val)
        if isinstance(val, (int, float)):
            return val
        return str(val).strip()

    def expand_choice_value(val):
        """Return a set of normalized equivalents considering choice mappings."""
        norm = normalize_param_value(val)
        if norm is None:
            return {None}
        s = str(norm).strip()
        equivalents = {norm, s}
        equivalents.update(value_to_labels.get(s, set()))
        equivalents.update(label_to_values.get(s, set()))
        return equivalents
    
    total_tool_name_matches = 0
    total_perfect_matches = 0
    total_actions = 0
    
    for pred_file in tqdm(prediction_files, desc="Evaluating actions"):
        traj_filename = pred_file.name.replace("_action_predictions.json", ".json")
        traj_file = trajectories_dir / traj_filename
        
        if not traj_file.exists():
            continue
        
        with open(pred_file, 'r') as f:
            pred_data = json.load(f)
        
        with open(traj_file, 'r') as f:
            traj_data = json.load(f)
        
        # Handle different trajectory formats:
        # Format 1: steps have 'action' key with 'tool_name' and 'parameters'
        # Format 2: steps have 'tool_name' and 'parameters' directly
        gt_actions = []
        for step in traj_data:
            if 'action' in step:
                gt_actions.append(step['action'])
            elif 'tool_name' in step:
                gt_actions.append({
                    'tool_name': step.get('tool_name'),
                    'parameters': step.get('parameters', {})
                })
        
        pred_actions = pred_data.get('predictions', [])
        
        file_tool_name_matches = 0
        file_perfect_matches = 0
        file_actions = 0
        action_details = []
        
        for idx, (gt_action, pred_action) in enumerate(zip(gt_actions[:len(pred_actions)], pred_actions)):
            file_actions += 1
            total_actions += 1
            
            tool_name_match = gt_action.get('tool_name') == pred_action.get('tool_name')
            params_match = False
            param_details = {}
            
            if tool_name_match:
                file_tool_name_matches += 1
                total_tool_name_matches += 1
                
                gt_params = gt_action.get('parameters', {})
                pred_params = pred_action.get('parameters', {})
                
                params_match = True
                for key, gt_value in gt_params.items():
                    pred_value = pred_params.get(key)
                    gt_equiv = expand_choice_value(gt_value)
                    pred_equiv = expand_choice_value(pred_value)
                    param_match = bool(gt_equiv & pred_equiv)
                    param_details[key] = {
                        'gt': gt_value,
                        'pred': pred_value,
                        'match': param_match
                    }
                    if not param_match:
                        params_match = False
                
                if params_match:
                    file_perfect_matches += 1
                    total_perfect_matches += 1
            
            action_details.append({
                'step': idx,
                'tool_name_match': tool_name_match,
                'perfect_match': tool_name_match and params_match,
                'gt_tool_name': gt_action.get('tool_name'),
                'pred_tool_name': pred_action.get('tool_name'),
                'parameter_details': param_details
            })
        
        # Extract base filename
        base_filename = pred_file.name.replace("_action_predictions.json", "")
        
        file_result = {
            'filename': base_filename,
            'prediction_file': pred_file.name,
            'trajectory_file': traj_filename,
            'total_actions': file_actions,
            'tool_name_matches': file_tool_name_matches,
            'perfect_matches': file_perfect_matches,
            'tool_name_accuracy': file_tool_name_matches / file_actions if file_actions > 0 else 0.0,
            'perfect_match_accuracy': file_perfect_matches / file_actions if file_actions > 0 else 0.0,
            'action_details': action_details
        }
        
        results_per_file[base_filename] = file_result
    
    # Save per-file results
    action_results_dir = output_dir / "action_predictions"
    action_results_dir.mkdir(exist_ok=True)
    
    for filename, file_result in results_per_file.items():
        file_output = action_results_dir / f"{filename}_action_evaluation.json"
        with open(file_output, 'w') as f:
            json.dump({
                **file_result,
                'model': model_name,
                'timestamp': datetime.now().isoformat()
            }, f, indent=2)
    
    # Create summary
    tool_name_accuracy = total_tool_name_matches / total_actions if total_actions > 0 else 0
    perfect_match_accuracy = total_perfect_matches / total_actions if total_actions > 0 else 0
    
    summary = {
        'model': model_name,
        'evaluation_type': 'action_prediction',
        'timestamp': datetime.now().isoformat(),
        'success': True,
        'metrics': {
            'tool_name_accuracy': float(tool_name_accuracy),
            'perfect_match_accuracy': float(perfect_match_accuracy),
            'total_actions': total_actions,
            'tool_name_matches': total_tool_name_matches,
            'perfect_matches': total_perfect_matches,
            'num_files': len(results_per_file)
        }
    }
    
    print(f"✅ Tool name accuracy: {tool_name_accuracy:.3f}")
    print(f"✅ Perfect match accuracy (tool name + all parameters): {perfect_match_accuracy:.3f}")
    
    return results_per_file, summary


def main():
    parser = argparse.ArgumentParser(
        description="Evaluate state and action predictions for workflows"
    )
    parser.add_argument(
        "--workflow-folder",
        type=str,
        required=True,
        help="Path to the workflow folder (e.g., dep_graph_workflows/anthropic/claude-sonnet-4.5)"
    )
    parser.add_argument(
        "--model-name",
        type=str,
        default=None,
        help="Model name for evaluation (defaults to extracting from workflow folder path)"
    )
    parser.add_argument(
        "--k",
        type=int,
        default=5,
        help="Maximum k value to evaluate for state predictions (default: 5)"
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=None,
        help="Output directory for evaluation results (default: src/evaluation_results)"
    )
    parser.add_argument(
        "--state-preds-dir",
        type=str,
        default=None,
        help="Directory containing state predictions (default: src/wow/data_files/state_preds/{model_name})"
    )
    parser.add_argument(
        "--action-preds-dir",
        type=str,
        default=None,
        help="Directory containing action predictions (default: src/wow/data_files/action_preds/{model_name})"
    )
    parser.add_argument(
        "--trajectories-dir",
        type=str,
        default=None,
        help="Directory containing trajectory files (default: src/wow/data_files/trajectories)"
    )
    
    args = parser.parse_args()
    
    # Resolve paths
    script_dir = Path(__file__).parent
    base_dir = script_dir.parent.parent.parent.parent
    
    workflow_folder = Path(args.workflow_folder)
    if not workflow_folder.is_absolute():
        # If relative, assume it's relative to the sampling directory
        workflow_folder = script_dir / workflow_folder
    
    # Determine model name
    if args.model_name:
        model_name = args.model_name
    else:
        # Try to extract from workflow folder path
        # e.g., dep_graph_workflows/anthropic/claude-sonnet-4.5 -> claude-sonnet-4.5
        model_name = workflow_folder.name
        if model_name in ["anthropic", "dep_graph_workflows"]:
            # Go up one level if needed
            model_name = workflow_folder.parent.name
    
    # Set output directory - create a folder with timestamp
    if args.output_dir:
        output_base = Path(args.output_dir)
    else:
        output_base = base_dir / "src" / "evaluation_results"
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = output_base / f"{model_name.replace('-', '_')}_{timestamp}"
    output_dir.mkdir(parents=True, exist_ok=True)
    
    # Resolve custom prediction directories
    state_preds_dir = Path(args.state_preds_dir) if args.state_preds_dir else None
    if state_preds_dir and not state_preds_dir.is_absolute():
        state_preds_dir = script_dir / state_preds_dir
        
    action_preds_dir = Path(args.action_preds_dir) if args.action_preds_dir else None
    if action_preds_dir and not action_preds_dir.is_absolute():
        action_preds_dir = script_dir / action_preds_dir
    
    trajectories_dir = Path(args.trajectories_dir) if args.trajectories_dir else None
    if trajectories_dir and not trajectories_dir.is_absolute():
        trajectories_dir = script_dir / trajectories_dir

    print(f"\n{'='*80}")
    print(f"Running evaluations for model: {model_name}")
    print(f"Workflow folder: {workflow_folder}")
    if state_preds_dir:
        print(f"State predictions dir: {state_preds_dir}")
    if action_preds_dir:
        print(f"Action predictions dir: {action_preds_dir}")
    print(f"Output directory: {output_dir}")
    print(f"{'='*80}\n")
    
    # Evaluate state predictions per file
    print("\n" + "="*80)
    print("STATE PREDICTION EVALUATION")
    print("="*80)
    state_evaluator = StatePredictionEvaluator(model_name)
    state_results_per_file, state_summary = evaluate_state_predictions_per_file(
        state_evaluator, model_name, base_dir, args.k, output_dir, state_preds_dir, trajectories_dir
    )
    
    # Evaluate action predictions per file
    print("\n" + "="*80)
    print("ACTION PREDICTION EVALUATION")
    print("="*80)
    action_evaluator = ActionPredictionEvaluator(model_name)
    action_results_per_file, action_summary = evaluate_action_predictions_per_file(
        action_evaluator, model_name, base_dir, output_dir, action_preds_dir, trajectories_dir
    )
    
    # Create conclusion/summary file
    conclusion = {
        'model': model_name,
        'timestamp': datetime.now().isoformat(),
        'workflow_folder': str(workflow_folder),
        'state_prediction_summary': state_summary,
        'action_prediction_summary': action_summary,
        'files_evaluated': {
            'state_predictions': len(state_results_per_file),
            'action_predictions': len(action_results_per_file)
        }
    }
    
    conclusion_file = output_dir / "conclusion.json"
    with open(conclusion_file, 'w') as f:
        json.dump(conclusion, f, indent=2)
    print(f"\n✅ Conclusion/summary saved to: {conclusion_file}")
    
    # Print summary
    print("\n" + "="*80)
    print("EVALUATION SUMMARY")
    print("="*80)
    print(f"\nState Prediction Evaluation:")
    if state_summary.get('success', True):
        step_accuracy = state_summary.get('step_accuracy', {})
        for step_pos in sorted(step_accuracy.keys(), key=lambda x: int(x.split('_')[1])):
            step_data = step_accuracy[step_pos]
            print(f"  {step_pos}: Full match rate = {step_data.get('avg_full_match_rate', 0):.3f}, "
                  f"Audit IoU = {step_data.get('avg_partial_iou', 0):.3f} "
                  f"(n={step_data.get('num_samples', 0)})")
    else:
        print(f"  Error: {state_summary.get('error', 'Unknown error')}")
    
    print(f"\nAction Prediction Evaluation:")
    if action_summary.get('success', True):
        metrics = action_summary.get('metrics', {})
        print(f"  Tool name accuracy: {metrics.get('tool_name_accuracy', 0):.3f}")
        print(f"  Perfect match accuracy: {metrics.get('perfect_match_accuracy', 0):.3f}")
        print(f"  Total actions: {metrics.get('total_actions', 0)}")
    else:
        print(f"  Error: {action_summary.get('error', 'Unknown error')}")
    
    print(f"\n✅ Results saved to: {output_dir}")
    print("\n" + "="*80)


if __name__ == "__main__":
    main()

