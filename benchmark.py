#!/usr/bin/env python3
"""
Benchmark script for evaluating model performance on world-of-workflows tasks.

This is the main user-facing script for running benchmarks and reproducing paper results.

Runs comprehensive benchmarks:
1. State prediction (regular and custom schema via LLM-generated schemas)
2. Action prediction (regular and custom schema via LLM-generated schemas)
3. Constraint violation prediction
4. Agentic task completion (with optional audit information)

And evaluates the results.

Fixed data paths:
- Trajectories: src/wow/data_files/trajectories/
- Constraint data: src/wow/data_files/constraint_violation_data/
- Task completion data: src/wow/data_files/task_completion_data/

When custom schema is enabled, schemas are generated dynamically using LLM with MCP tools.
"""

import asyncio
import json
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, Optional, Tuple
from collections import defaultdict
import tyro
import numpy as np
from wow.environment.agent import WorldModelAgent
from wow.environment.generators.constraint_tasks import generate_constraint_violation_predictions
from wow.environment.generators.states import generate_state_predictions
from wow.environment.generators.actions import generate_action_predictions_batch
from dotenv import load_dotenv

load_dotenv()

# Fixed data paths
TRAJECTORIES_DIR = Path("src/wow/data_files/trajectories")
CONSTRAINT_DATA_DIR = Path("src/wow/data_files/constraint_violation_data")
ACTION_PRED_DIR = Path("src/wow/data_files/action_pred")
STATE_PRED_DIR = Path("src/wow/data_files/state_pred")


async def benchmark_state_predictions(agent: WorldModelAgent, trajectories_dir: Path, output_dir: Path, custom_schema_path: Path = None):
    """Benchmark state predictions on all trajectory files."""
    return await generate_state_predictions(agent, trajectories_dir, output_dir, custom_schema_path)


async def benchmark_action_predictions(agent: WorldModelAgent, trajectories_dir: Path, output_dir: Path, custom_schema_path: Path = None, max_state_diffs: int = 20):
    """Benchmark action predictions on all trajectory files."""
    return await generate_action_predictions_batch(agent, trajectories_dir, output_dir, custom_schema_path, max_state_diffs)


async def benchmark_constraint_predictions(agent: WorldModelAgent, output_dir: Path, with_audits: bool = True):
    """Benchmark constraint violation predictions

    Args:
        agent: WorldModelAgent instance
        output_dir: Directory to save results
        with_audits: If True, include audit information (mode='state_action'). If False, use action_only mode
    """
    output_file = output_dir / 'constraint_predictions.json'

    # Convert with_audits flag to mode
    mode = "state_action" if with_audits else "action_only"

    results = await generate_constraint_violation_predictions(
        agent=agent,
        data_folder=CONSTRAINT_DATA_DIR,
        trajectory_type="all",
        mode=mode,
        perfect_schema=True,
        output_file=output_file
    )

    return results


async def benchmark_agentic_tasks(model: str, output_dir: Path, with_audits: bool, max_steps: int):
    """Benchmark agentic task completion (includes prediction + evaluation)

    Args:
        model: Model identifier (e.g., 'anthropic/claude-sonnet-4.5')
        output_dir: Directory to save results
        with_audits: Whether to include audit information in agent observations
        max_steps: Maximum number of steps per task before timeout
    """
    from wow.environment.generators.agentic_tasks import solve_all_agentic_tasks
    
    return await solve_all_agentic_tasks(
        model=model,
        with_audits=with_audits,
        output_folder=str(output_dir),
        max_steps=max_steps
    )


def evaluate_state_predictions_per_file(
    evaluator,
    model_name: str,
    k: int,
    output_dir: Path,
    state_pred_dir: Path,
    trajectories_dir: Path
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Evaluate state predictions per file, tracking accuracy per step position.

    For each trajectory, evaluates steps 1 to n and puts accuracy in step buckets.
    After all trajectories, computes average accuracy per bucket for steps 1 to k.
    """
    return evaluator.evaluate_predictions_with_step_buckets(
        k=k,
        predictions_dir=state_pred_dir,
        trajectories_dir=trajectories_dir,
        output_dir=output_dir,
        compute_per_subdir_metrics=False
    )


def evaluate_action_predictions_per_file(
    evaluator,
    model_name: str,
    output_dir: Path,
    action_pred_dir: Path,
    trajectories_dir: Path
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Evaluate action predictions per file and return per-file results and summary"""
    return evaluator.evaluate_predictions_per_file(
        predictions_dir=action_pred_dir,
        trajectories_dir=trajectories_dir,
        output_dir=output_dir,
        compute_per_subdir_metrics=False
    )


def evaluate_predictions(model_name: str, output_dir: Path, k: int = 5):
    """Run evaluations on all prediction results
    
    Args:
        model_name: Name of the model being evaluated
        output_dir: Directory containing prediction results
        k: Maximum k value to evaluate for state predictions (default: 5)
    """
    from wow.environment.evaluation import (
        evaluate_constraint_predictions,
        StatePredictionEvaluator,
        ActionPredictionEvaluator
    )
    
    evaluation_results = {}

    # Evaluate state predictions - regular schema (per-file)
    regular_state_dir = output_dir / "state_preds_regular"
    if regular_state_dir.exists():
        evaluator = StatePredictionEvaluator(model_name)
        state_results_per_file, state_summary = evaluate_state_predictions_per_file(
            evaluator=evaluator,
            model_name=model_name,
            k=k,
            output_dir=output_dir,
            state_pred_dir=regular_state_dir,
            trajectories_dir=TRAJECTORIES_DIR
        )
        eval_file = output_dir / 'state_evaluation_regular.json'
        with open(eval_file, "w") as f:
            json.dump(state_summary, f, indent=2)
        evaluation_results["state_evaluation_regular"] = state_summary

    # Evaluate state predictions - custom schema (per-file)
    custom_state_dir = output_dir / "state_preds_custom"
    if custom_state_dir.exists():
        evaluator = StatePredictionEvaluator(model_name)
        state_results_per_file_custom, state_summary_custom = evaluate_state_predictions_per_file(
            evaluator=evaluator,
            model_name=model_name,
            k=k,
            output_dir=output_dir,
            state_pred_dir=custom_state_dir,
            trajectories_dir=TRAJECTORIES_DIR
        )
        eval_file = output_dir / 'state_evaluation_custom.json'
        with open(eval_file, "w") as f:
            json.dump(state_summary_custom, f, indent=2)
        evaluation_results["state_evaluation_custom"] = state_summary_custom

    # Evaluate action predictions - regular schema (per-file)
    regular_action_dir = output_dir / "action_preds_regular"
    if regular_action_dir.exists():
        evaluator = ActionPredictionEvaluator(model_name)
        action_results_per_file, action_summary = evaluate_action_predictions_per_file(
            evaluator=evaluator,
            model_name=model_name,
            output_dir=output_dir,
            action_pred_dir=regular_action_dir,
            trajectories_dir=TRAJECTORIES_DIR
        )
        eval_file = output_dir / 'action_evaluation_regular.json'
        with open(eval_file, "w") as f:
            json.dump(action_summary, f, indent=2)
        evaluation_results["action_evaluation_regular"] = action_summary

    # Evaluate action predictions - custom schema (per-file)
    custom_action_dir = output_dir / "action_preds_custom"
    if custom_action_dir.exists():
        evaluator = ActionPredictionEvaluator(model_name)
        action_results_per_file_custom, action_summary_custom = evaluate_action_predictions_per_file(
            evaluator=evaluator,
            model_name=model_name,
            output_dir=output_dir,
            action_pred_dir=custom_action_dir,
            trajectories_dir=TRAJECTORIES_DIR
        )
        eval_file = output_dir / 'action_evaluation_custom.json'
        with open(eval_file, "w") as f:
            json.dump(action_summary_custom, f, indent=2)
        evaluation_results["action_evaluation_custom"] = action_summary_custom

    # Evaluate constraint predictions
    constraint_file = output_dir / 'constraint_predictions.json'
    if constraint_file.exists():
        constraint_eval = evaluate_constraint_predictions(constraint_file)
        eval_file = output_dir / 'constraint_evaluation.json'
        with open(eval_file, "w") as f:
            json.dump(constraint_eval, f, indent=2)
        evaluation_results["constraint_evaluation"] = constraint_eval

    return evaluation_results


def evaluate_existing_action_predictions(model_dir: Path, trajectories_dir: Path) -> Dict[str, Any]:
    """Evaluate action predictions from nested model directory structure

    Args:
        model_dir: Path to model predictions (e.g., action_pred/anthropic/claude-sonnet-4.5)
        trajectories_dir: Path to trajectory files

    Returns:
        Dictionary with evaluation results
    """
    from wow.environment.evaluation import ActionPredictionEvaluator

    # Extract model name from path structure
    parts = model_dir.parts
    if 'action_pred' in parts:
        idx = parts.index('action_pred')
        model_name = '/'.join(parts[idx+1:])
    else:
        model_name = model_dir.name

    evaluator = ActionPredictionEvaluator(model_name)
    results_per_file, summary = evaluator.evaluate_predictions_per_file(
        predictions_dir=model_dir,
        trajectories_dir=trajectories_dir,
        output_dir=None,
        compute_per_subdir_metrics=True
    )

    # Transform summary to match expected output format
    return {
        'total_actions': summary['metrics']['total_actions'],
        'tool_name_matches': summary['metrics']['tool_name_matches'],
        'perfect_matches': summary['metrics']['perfect_matches'],
        'tool_name_accuracy': summary['metrics']['tool_name_accuracy'],
        'perfect_match_accuracy': summary['metrics']['perfect_match_accuracy'],
        'per_subdir_results': summary.get('per_subdir_results', {}),
        'per_file_results': list(results_per_file.values())
    }


def evaluate_existing_state_predictions(model_dir: Path, trajectories_dir: Path) -> Dict[str, Any]:
    """Evaluate state predictions from nested model directory structure

    Args:
        model_dir: Path to model predictions (e.g., state_pred/anthropic/claude-sonnet-4.5)
        trajectories_dir: Path to trajectory files

    Returns:
        Dictionary with evaluation results
    """
    from wow.environment.evaluation import StatePredictionEvaluator

    # Extract model name from path structure
    parts = model_dir.parts
    if 'state_pred' in parts:
        idx = parts.index('state_pred')
        model_name = '/'.join(parts[idx+1:])
    else:
        model_name = model_dir.name

    evaluator = StatePredictionEvaluator(model_name)

    # Use k=5 to evaluate state predictions (most files have k=5)
    results_per_file, summary = evaluator.evaluate_predictions_with_step_buckets(
        k=5,
        predictions_dir=model_dir,
        trajectories_dir=trajectories_dir,
        output_dir=None,
        compute_per_subdir_metrics=True
    )

    # Transform to match expected output format
    # Calculate overall metrics from per-file results
    total_steps = 0
    full_matches = 0
    partial_ious = []

    for file_result in results_per_file.values():
        full_rollout_acc = file_result.get('full_rollout_acc', [])
        partial_rollout_acc = file_result.get('partial_rollout_acc', [])
        total_steps += len(full_rollout_acc)
        full_matches += sum(full_rollout_acc)
        partial_ious.extend(partial_rollout_acc)

    # Transform per-subdir results
    per_subdir_results = {}
    for subdir, subdir_summary in summary.get('per_subdir_results', {}).items():
        # Aggregate across all steps for this subdir
        subdir_total_steps = sum(step_data['num_samples'] for step_data in subdir_summary.values())
        subdir_full_matches = sum(
            int(step_data['avg_full_match_rate'] * step_data['num_samples'])
            for step_data in subdir_summary.values()
        )
        subdir_ious = [
            step_data['avg_partial_iou']
            for step_data in subdir_summary.values()
            for _ in range(step_data['num_samples'])
        ]

        per_subdir_results[subdir] = {
            'total_steps': subdir_total_steps,
            'full_matches': subdir_full_matches,
            'full_match_rate': float(subdir_full_matches / subdir_total_steps) if subdir_total_steps > 0 else 0.0,
            'avg_partial_iou': float(np.mean(subdir_ious)) if subdir_ious else 0.0
        }

    return {
        'total_steps': total_steps,
        'full_matches': full_matches,
        'full_match_rate': float(full_matches / total_steps) if total_steps > 0 else 0.0,
        'avg_partial_iou': float(np.mean(partial_ious)) if partial_ious else 0.0,
        'per_subdir_results': per_subdir_results,
        'per_file_results': [
            {
                'file': filename,
                'subdir': result.get('subdir', ''),
                'total_steps': len(result.get('full_rollout_acc', [])),
                'full_matches': sum(result.get('full_rollout_acc', [])),
                'avg_partial_iou': float(np.mean(result.get('partial_rollout_acc', []))) if result.get('partial_rollout_acc') else 0.0,
                'full_match_rate': float(np.mean(result.get('full_rollout_acc', []))) if result.get('full_rollout_acc') else 0.0
            }
            for filename, result in results_per_file.items()
        ]
    }


def evaluate_all_existing_predictions(
    action_pred_base: Path = ACTION_PRED_DIR,
    state_pred_base: Path = STATE_PRED_DIR,
    trajectories_dir: Path = TRAJECTORIES_DIR,
    output_file: Path = None
) -> Dict[str, Any]:
    """Evaluate all existing predictions for all models
    
    Args:
        action_pred_base: Base directory containing action predictions organized by model
        state_pred_base: Base directory containing state predictions organized by model
        trajectories_dir: Directory containing trajectory files
        output_file: Optional path to save results
        
    Returns:
        Dictionary with evaluation results for all models
    """
    print("=" * 80)
    print("BENCHMARK EVALUATION - EXISTING PREDICTIONS")
    print("=" * 80)
    
    # Discover available models
    action_models = []
    state_models = []
    
    if action_pred_base.exists():
        for provider_dir in action_pred_base.iterdir():
            if provider_dir.is_dir():
                for model_dir in provider_dir.iterdir():
                    if model_dir.is_dir():
                        action_models.append(f"{provider_dir.name}/{model_dir.name}")
    
    if state_pred_base.exists():
        for provider_dir in state_pred_base.iterdir():
            if provider_dir.is_dir():
                for model_dir in provider_dir.iterdir():
                    if model_dir.is_dir():
                        state_models.append(f"{provider_dir.name}/{model_dir.name}")
    
    print(f"\nFound action prediction models: {action_models}")
    print(f"Found state prediction models: {state_models}")
    
    all_results = {}
    
    # Evaluate each model
    for model_path in sorted(set(action_models + state_models)):
        print(f"\n{'=' * 60}")
        print(f"Evaluating model: {model_path}")
        print("=" * 60)
        
        model_results = {'model': model_path}
        
        # Action predictions
        action_model_dir = action_pred_base / model_path
        if action_model_dir.exists():
            print(f"\n📊 Action Predictions:")
            action_results = evaluate_existing_action_predictions(action_model_dir, trajectories_dir)
            model_results['action_predictions'] = {
                'total_actions': action_results['total_actions'],
                'tool_name_accuracy': action_results['tool_name_accuracy'],
                'perfect_match_accuracy': action_results['perfect_match_accuracy'],
                'num_files': len(action_results['per_file_results']),
                'per_subdir': action_results['per_subdir_results']
            }
            print(f"  Total actions: {action_results['total_actions']}")
            print(f"  Tool name accuracy: {action_results['tool_name_accuracy']:.3f}")
            print(f"  Perfect match accuracy: {action_results['perfect_match_accuracy']:.3f}")
            for subdir, subdir_res in action_results['per_subdir_results'].items():
                print(f"    {subdir}: {subdir_res['perfect_match_accuracy']:.3f} ({subdir_res['total_actions']} actions)")
        
        # State predictions
        state_model_dir = state_pred_base / model_path
        if state_model_dir.exists():
            print(f"\n📊 State Predictions:")
            state_results = evaluate_existing_state_predictions(state_model_dir, trajectories_dir)
            model_results['state_predictions'] = {
                'total_steps': state_results['total_steps'],
                'full_match_rate': state_results['full_match_rate'],
                'avg_partial_iou': state_results['avg_partial_iou'],
                'num_files': len(state_results['per_file_results']),
                'per_subdir': state_results['per_subdir_results']
            }
            print(f"  Total steps: {state_results['total_steps']}")
            print(f"  Full match rate: {state_results['full_match_rate']:.3f}")
            print(f"  Average partial IoU: {state_results['avg_partial_iou']:.3f}")
            for subdir, subdir_res in state_results['per_subdir_results'].items():
                print(f"    {subdir}: IoU={subdir_res['avg_partial_iou']:.3f} ({subdir_res['total_steps']} steps)")
        
        all_results[model_path] = model_results
    
    # Create output
    output_data = {
        'timestamp': datetime.now().isoformat(),
        'trajectories_dir': str(trajectories_dir),
        'action_pred_dir': str(action_pred_base),
        'state_pred_dir': str(state_pred_base),
        'results': all_results
    }
    
    # Save results
    if output_file is None:
        output_file = Path("benchmark_eval_results.json")
    
    # Ensure output directory exists
    output_file.parent.mkdir(parents=True, exist_ok=True)
    
    with open(output_file, 'w') as f:
        json.dump(output_data, f, indent=2)
    
    print(f"\n✅ Results saved to: {output_file}")
    
    # Print summary table
    print("\n" + "=" * 80)
    print("SUMMARY")
    print("=" * 80)
    print(f"\n{'Model':<40} {'Action Acc':<15} {'State IoU':<15}")
    print("-" * 70)
    for model, result in all_results.items():
        action_acc = result.get('action_predictions', {}).get('perfect_match_accuracy', 'N/A')
        state_iou = result.get('state_predictions', {}).get('avg_partial_iou', 'N/A')
        action_str = f"{action_acc:.3f}" if isinstance(action_acc, float) else action_acc
        state_str = f"{state_iou:.3f}" if isinstance(state_iou, float) else state_iou
        print(f"{model:<40} {action_str:<15} {state_str:<15}")
    
    return output_data


async def run_benchmark(
    model: str,
    output_base_dir: str = "benchmark_results",
    run_state: bool = False,
    run_action: bool = False,
    run_constraint: bool = False,
    run_agentic: bool = False,
    custom_schema: bool = False,
    max_state_diffs: int = 20,
    constraint_with_audits: bool = True,
    agentic_with_audits: bool = False,
    agentic_max_steps: int = 50
):
    """Run complete benchmark suite for a given model"""
    # Lazy imports for heavy dependencies
    from wow.environment.agent import WorldModelAgent
    
    output_dir = Path(output_base_dir) / model
    output_dir.mkdir(parents=True, exist_ok=True)

    # Initialize agent only if needed
    agent = None
    if run_state or run_action or run_constraint:
        agent = WorldModelAgent(model=model)
        await agent.initialize_mcp_server("full")

    # Generate custom schemas if requested
    custom_schema_path = None
    if custom_schema and (run_state or run_action):
        from wow.environment.schema_generation.agentic import generate_schemas_for_trajectories
        custom_schema_path = await generate_schemas_for_trajectories(
            model=model.split("/")[-1] if "/" in model else model,
            trajectories_dir=TRAJECTORIES_DIR,
            output_dir=output_dir
        )

    # Run benchmarks
    state_results = None
    action_results = None
    constraint_results = None
    agentic_results = None
    evaluation_results = None

    if run_state:
        state_results = await benchmark_state_predictions(
            agent, TRAJECTORIES_DIR, output_dir, custom_schema_path
        )

    if run_action:
        action_results = await benchmark_action_predictions(
            agent, TRAJECTORIES_DIR, output_dir, custom_schema_path, max_state_diffs
        )

    if run_constraint:
        constraint_results = await benchmark_constraint_predictions(agent, output_dir, with_audits=constraint_with_audits)

    if run_agentic:
        agentic_results = await benchmark_agentic_tasks(
            model, output_dir / "agentic_task_results", agentic_with_audits, agentic_max_steps
        )

    # Run evaluations
    if run_state or run_action or run_agentic:
        evaluation_results = evaluate_predictions(model, output_dir)

    # Save summary
    benchmark_summary = {
        "model": model,
        "config": {
            "trajectories_dir": str(TRAJECTORIES_DIR),
            "constraint_data_dir": str(CONSTRAINT_DATA_DIR),
            "use_custom_schema": custom_schema,
            "max_state_diffs": max_state_diffs
        },
        "results": {
            "state_predictions": state_results,
            "action_predictions": action_results,
            "constraint_predictions": constraint_results,
            "agentic_tasks": agentic_results,
            "evaluations": evaluation_results
        }
    }

    summary_file = output_dir / 'benchmark_summary.json'
    with open(summary_file, "w") as f:
        json.dump(benchmark_summary, f, indent=2)

    print(f"Benchmark summary saved to {summary_file}")


def main(
    model: str = "",
    output_dir: str = "benchmark_results",
    state: bool = False,
    action: bool = False,
    constraint: bool = False,
    agentic: bool = False,
    custom_schema: bool = False,
    max_state_diffs: int = 20,
    constraint_with_audits: bool = True,
    agentic_with_audits: bool = False,
    agentic_max_steps: int = 50,
    eval_existing: bool = False,
) -> None:
    """Benchmark model performance on world-of-workflows tasks.

    Args:
        model: Model identifier from OpenRouter (e.g., 'anthropic/claude-sonnet-4.5', 'openai/gpt-4o')
        output_dir: Base output directory for benchmark results
        state: Run state prediction benchmarks
        action: Run action prediction benchmarks
        constraint: Run constraint violation benchmarks
        agentic: Run agentic task completion benchmarks
        custom_schema: Use custom schema generation for state/action predictions
        max_state_diffs: Maximum number of state diffs to use for action prediction
        constraint_with_audits: Include audit information in constraint tasks (default: True)
        agentic_with_audits: Include audit information in agentic tasks
        agentic_max_steps: Maximum steps for agentic tasks
        eval_existing: Evaluate existing predictions in src/wow/data_files/{action_pred,state_pred}
    """
    if eval_existing:
        # Evaluate existing predictions without running new benchmarks
        evaluate_all_existing_predictions(
            action_pred_base=ACTION_PRED_DIR,
            state_pred_base=STATE_PRED_DIR,
            trajectories_dir=TRAJECTORIES_DIR,
            output_file=Path(output_dir) / "existing_predictions_evaluation.json"
        )
        return
    
    if not model:
        print("Error: --model is required when not using --eval-existing")
        return
    
    asyncio.run(run_benchmark(
        model=model,
        output_base_dir=output_dir,
        run_state=state,
        run_action=action,
        run_constraint=constraint,
        run_agentic=agentic,
        custom_schema=custom_schema,
        max_state_diffs=max_state_diffs,
        constraint_with_audits=constraint_with_audits,
        agentic_with_audits=agentic_with_audits,
        agentic_max_steps=agentic_max_steps
    ))


if __name__ == "__main__":
    tyro.cli(main)