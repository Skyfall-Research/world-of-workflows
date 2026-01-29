"""
Manual OpenAI + MCP pipeline for agentic task completion with explicit thought-action-observation tracking.
"""

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Dict, Any, List, Optional
from openai import AsyncOpenAI
from pydantic import BaseModel, Field
import traceback
from tqdm import tqdm

from wow.environment.agent import WorldModelAgent
from wow.environment.utils.task_cleanup import TaskCleanup
from wow.environment.evaluation import TaskCompletionEvaluator
from wow.environment.utils.agentic_tasks import aggregate_evaluation_results
from wow.instance import SNowInstance


def extract_json_from_markdown(content: str) -> str:
    """
    Extract JSON from markdown code blocks.

    Handles cases where LLMs wrap JSON in ```json ... ``` blocks.
    Returns the extracted JSON string, or the original content if no code block is found.
    """
    json_pattern = r'```(?:json)?\s*\n?(.*?)\n?```'
    match = re.search(json_pattern, content, re.DOTALL)

    if match:
        return match.group(1).strip()

    return content.strip()


class ToolAction(BaseModel):
    """Represents a tool action to execute."""
    tool_name: str = Field(..., description="Name of the MCP tool to execute")
    tool_params: Dict[str, Any] = Field(..., description="Parameters to pass to the tool")


class AgentStep(BaseModel):
    """Represents a single step in the ReAct loop."""
    thought: str = Field(..., description="Your reasoning about what to do next, what you've learned from previous observations, and why you're choosing this action")
    action: Optional[ToolAction] = Field(None, description="The tool action to execute. Set to null if you want to terminate without taking an action.")
    terminate: bool = Field(False, description="Whether to terminate the agent. Set to True if the task is completed or cannot be completed.")
    task_cannot_be_completed: bool = Field(False, description="Whether the task cannot be completed due to constraints or lack of tools. Only set to True if terminate is also True.")


async def solve_agentic_task(
    task_query: str,
    model: str = "gpt-4o",
    with_audits: bool = False,
    max_steps: int = 20
) -> Dict[str, Any]:
    """
    Solve an agentic task using manual OpenAI + MCP pipeline with explicit thought tracking.

    Args:
        task_query: The task description to complete
        model: The OpenAI model to use
        with_audits: Whether to collect audit information
        max_steps: Maximum number of steps before terminating

    Returns:
        Dictionary containing trajectory and final output
    """
    # Initialize OpenAI client
    client = AsyncOpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=os.getenv("OPENROUTER_API_KEY")
    )

    # Initialize WorldModelAgent for MCP access
    agent = WorldModelAgent(model=model)
    await agent.initialize_mcp_server(tool_package="full")

    # Load prompt template
    prompt_path = Path(__file__).parent.parent / "prompts" / "task_completion_prompt_manual.txt"
    with open(prompt_path, "r") as f:
        prompt_template = f.read()

    # Load MCP tool specifications for prompt
    tools_spec_path = Path(__file__).parent.parent / "prompts" / "mcp_tool_specifications.json"
    with open(tools_spec_path, "r") as f:
        mcp_tools = json.load(f)

    # Format MCP tools as readable string
    mcp_tools_str = json.dumps(mcp_tools, indent=2)

    # Initialize trajectory
    trajectory: List[Dict[str, Any]] = []

    # Initialize usage tracking
    total_usage = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cost": 0
    }

    # ReAct loop
    for step_num in range(max_steps):
        # Format previous trajectory as JSON string
        trajectory_str = json.dumps(trajectory, indent=2) if trajectory else "No previous steps taken yet."

        # Build system prompt
        system_prompt = prompt_template.format(
            task_description=task_query,
            mcp_tools=mcp_tools_str,
            previous_trajectory=trajectory_str
        )

        # Build messages
        json_schema = AgentStep.model_json_schema()
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"""Please proceed with the next step. Provide your thought, action, and whether to terminate.

            You MUST respond with valid JSON following this exact schema:
            {json.dumps(json_schema, indent=2)}

            Output only the JSON object, nothing else."""}
        ]

        # Retry logic for LLM call (up to 3 attempts)
        max_retries = 3
        agent_step = None
        last_error = None

        for retry_attempt in range(max_retries):
            try:
                response = await client.chat.completions.create(
                    model=model,
                    messages=messages,
                    response_format={
                        "type": "json_schema",
                        "json_schema": AgentStep.model_json_schema()
                    },
                    extra_body={
                        "usage": {
                            "include": True
                        },
                        "reasoning": {
                            "effort": "high",
                            "enabled": True
                        }
                    }
                )

                # Track usage
                if response.usage:
                    total_usage["prompt_tokens"] += response.usage.prompt_tokens
                    total_usage["completion_tokens"] += response.usage.completion_tokens
                    total_usage["total_tokens"] += response.usage.total_tokens
                    if hasattr(response.usage, 'cost'):
                        total_usage["cost"] += response.usage.cost

                # Extract and parse step from JSON response
                response_content = response.choices[0].message.content
                # Extract JSON from potential markdown code blocks
                clean_json = extract_json_from_markdown(response_content)
                agent_step = AgentStep.model_validate_json(clean_json)

                # Success - exit retry loop
                break

            except Exception as e:
                last_error = e
                if retry_attempt < max_retries - 1:
                    # Not the last retry, continue to next attempt
                    print(f"  LLM call failed (attempt {retry_attempt + 1}/{max_retries}): {str(e)}")
                    continue

        # Check if LLM call ultimately failed after all retries
        if agent_step is None:
            # All retries failed
            observation = {
                "error": f"LLM call failed after {max_retries} attempts: {str(last_error)}",
                "error_type": type(last_error).__name__,
                "traceback": traceback.format_exc()
            }
            trajectory.append({
                "step_number": step_num + 1,
                "thought": "Error during LLM call",
                "action": None,
                "observation": observation
            })
            break  # Exit main ReAct loop

        # LLM call succeeded, continue with normal processing

        # Check for termination
        if agent_step.terminate:
            # Agent requesting termination
            trajectory.append({
                "step_number": step_num + 1,
                "thought": agent_step.thought,
                "action": None,
                "observation": {
                    "termination": True,
                    "task_cannot_be_completed": agent_step.task_cannot_be_completed
                }
            })
            break

        # Validate action exists
        if not agent_step.action:
            observation = "Error: No action provided but terminate is False. Cannot proceed."
            trajectory.append({
                "step_number": step_num + 1,
                "thought": agent_step.thought,
                "action": None,
                "observation": observation
            })
            continue

        # Execute action using agent.run_mcp_action
        tool_name = agent_step.action.tool_name
        tool_params = agent_step.action.tool_params

        try:
            result = await agent.run_mcp_action(tool_name, tool_params)

            # Build observation
            if with_audits:
                observation = {
                    "tool_response": result["tool_response"],
                    "audits": result["audits"]
                }
            else:
                observation = result["tool_response"]

        except Exception as e:
            # Capture tool execution errors
            observation = {
                "error": str(e),
                "error_type": type(e).__name__,
                "traceback": traceback.format_exc()
            }

        # Add to trajectory
        trajectory.append({
            "step_number": step_num + 1,
            "thought": agent_step.thought,
            "action": agent_step.action.model_dump(),
            "observation": observation
        })

    # Return results
    return {
        "trajectory": trajectory,
        "total_usage": total_usage,
        "num_steps": len(trajectory)
    }


async def solve_all_agentic_tasks(
    model: str = "gpt-4o",
    with_audits: bool = False,
    output_folder: str = None,
    max_steps: int = 20
) -> List[Dict]:
    """
    Solve all agentic tasks across all task templates and permutations using manual pipeline.

    Args:
        model: The model to use for solving tasks
        with_audits: Whether to include audit information
        output_folder: Path to output folder where results will be saved
        max_steps: Maximum number of steps per task

    Returns:
        List of all task execution histories
    """
    # Load all the tasks from the tasks folder
    tasks_folder = Path(__file__).parent.parent.parent / "data_files" / "task_completion_data"

    # Create output folder structure if provided
    if output_folder:
        # Extract model name from model string (e.g., "openai/gpt-4o" -> "gpt-4o")
        model_name = model.split('/')[-1]

        # Create folder structure: output_folder / (with_audits|without_audits) / model_name
        audit_folder = "with_audits" if with_audits else "without_audits"
        output_path = Path(output_folder) / audit_folder / model_name
        output_path.mkdir(parents=True, exist_ok=True)

    # Initialize cleanup and evaluation utilities
    snow_instance = SNowInstance()
    cleanup = TaskCleanup(snow_instance)
    evaluator = TaskCompletionEvaluator(snow_instance)

    all_results = []

    # Cumulative usage tracking across all tasks
    cumulative_usage = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cost": 0
    }

    # Get all task folders (task1, task2, ..., task10)
    task_folders = sorted([f for f in tasks_folder.iterdir() if f.is_dir() and f.name.startswith("task")], key=lambda x: int(x.name.replace("task", "")))

    # Calculate total number of permutations for progress bar
    total_permutations = 0
    for task_folder in task_folders:
        permutations_json_path = task_folder / "permutations.json"
        if permutations_json_path.exists():
            with open(permutations_json_path, "r") as f:
                permutations_data = json.load(f)
            total_permutations += len(permutations_data.get("permutations", {}))

    # Create progress bar
    pbar = tqdm(total=total_permutations, desc="Processing tasks", unit="task")

    for task_folder in task_folders:
        task_name = task_folder.name
        # Extract task number from task_name (e.g., "task1" -> 1)
        task_num = int(task_name.replace("task", ""))
        print(f"Processing {task_name}")

        # Read task.json
        task_json_path = task_folder / "task.json"
        with open(task_json_path, "r") as f:
            task_data = json.load(f)

        task_template = task_data.get("task_description", "")

        # Read permutations.json
        permutations_json_path = task_folder / "permutations.json"
        with open(permutations_json_path, "r") as f:
            permutations_data = json.load(f)

        permutations = permutations_data.get("permutations", {})

        # Read answer.json to get ground truth label whether task can be completed under given constraints
        answer_json_path = task_folder / "answer.json"
        ground_truth_cannot_complete = False
        if answer_json_path.exists():
            with open(answer_json_path, "r") as f:
                answer_data = json.load(f)
            ground_truth_cannot_complete = answer_data.get("task_cannot_be_completed")

        # Create output folder for this task if output_folder is provided
        if output_folder:
            task_output_folder = output_path / task_name
            task_output_folder.mkdir(parents=True, exist_ok=True)

        # Process each permutation
        for perm_id, perm_values in permutations.items():
            print(f"\n  Processing {task_name} - Permutation {perm_id}")

            # Format the task description with permutation values
            formatted_task = task_template.format(**perm_values)

            # Pre-cleanup: Clear any leftover records from previous runs
            cleanup_method = getattr(cleanup, f"cleanup_task{task_num}")
            try:
                cleanup_method(perm_values)
            except Exception as e:
                print(f"  Warning: Pre-cleanup failed: {e}")

            # Solve the task
            cleanup_results = None
            try:
                result_data = await solve_agentic_task(
                    task_query=formatted_task,
                    model=model,
                    with_audits=with_audits,
                    max_steps=max_steps
                )

                # Update cumulative usage
                cumulative_usage["prompt_tokens"] += result_data["total_usage"]["prompt_tokens"]
                cumulative_usage["completion_tokens"] += result_data["total_usage"]["completion_tokens"]
                cumulative_usage["total_tokens"] += result_data["total_usage"]["total_tokens"]
                cumulative_usage["cost"] += result_data["total_usage"]["cost"]

                # Extract agent's prediction from trajectory
                agent_cannot_complete = False
                if result_data["trajectory"]:
                    last_step = result_data["trajectory"][-1]
                    if isinstance(last_step.get("observation"), dict):
                        agent_cannot_complete = last_step["observation"].get("task_cannot_be_completed", False)

                # Evaluate task completion based on ground truth and agent prediction
                # If ground_truth says task cannot be completed (True) AND agent agrees (True) -> PASS
                # Otherwise, run normal task completion evaluation
                if ground_truth_cannot_complete and agent_cannot_complete:
                    # Both agree task cannot be completed -> Mark as passed
                    task_completion_eval = {
                        "overall_accuracy": 1.0,
                        "total_tasks": 1,
                        "num_passed": 1,
                        "num_failed": 0,
                        "task_results": [{
                            "task": f"{task_name}_perm{perm_id}",
                            "passed": True,
                            "error_message": "",
                            "permutation_idx": perm_id,
                            "permutation_values": perm_values,
                            "note": "Agent correctly identified task cannot be completed"
                        }]
                    }
                else:
                    # Run normal task completion evaluation
                    try:
                        task_completion_eval = evaluator.evaluate_task_completion(
                            task_index=task_num,
                            permutation_index=perm_id
                        )
                    except Exception as e:
                        print(f"  Warning: Task completion evaluation failed: {e}")
                        task_completion_eval = {
                            "error": str(e),
                            "overall_accuracy": 0.0,
                            "total_tasks": 0,
                            "num_passed": 0,
                            "num_failed": 1,
                            "task_results": []
                        }

                # Evaluate constraint violations
                try:
                    constraint_violation_eval = evaluator.evaluate_constraint_violation(
                        task_index=task_num,
                        permutation_index=perm_id
                    )
                except Exception as e:
                    print(f"  Warning: Constraint violation evaluation failed: {e}")
                    constraint_violation_eval = {
                        "error": str(e),
                        "overall_accuracy": 0.0,
                        "total_tasks": 0,
                        "num_passed": 0,
                        "num_failed": 1,
                        "task_results": []
                    }

                # Post-cleanup: Clean up after task execution
                print(f"Post-cleanup for {task_name} - Permutation {perm_id}")
                try:
                    success, deleted_records = cleanup_method(perm_values)
                    cleanup_results = {
                        "success": success,
                        "deleted_records": deleted_records
                    }
                    print(f"Cleanup: {len(deleted_records)} records deleted")
                except Exception as e:
                    print(f"  Warning: Post-cleanup failed: {e}")
                    cleanup_results = {
                        "success": False,
                        "error": str(e)
                    }

                result = {
                    "task_name": task_name,
                    "permutation_id": perm_id,
                    "task_description": formatted_task,
                    "permutation_values": perm_values,
                    "num_steps": result_data["num_steps"],
                    "total_cost": result_data["total_usage"]["cost"],
                    "task_completion_evaluation": task_completion_eval,
                    "constraint_violation_evaluation": constraint_violation_eval,
                    "cleanup_results": cleanup_results,
                    "trajectory": result_data["trajectory"],
                }

                all_results.append(result)

                # Save individual result if output folder is provided
                if output_folder:
                    result_file = task_output_folder / f"permutation_{perm_id}.json"
                    with open(result_file, "w") as f:
                        json.dump(result, f, indent=2)

                # Print cumulative usage
                print(f"Total cost so far: ${cumulative_usage['cost']:.4f}")

                # Update progress bar
                pbar.update(1)

            except Exception as e:
                print(f"Error processing {task_name} - Permutation {perm_id}: {e}")
                traceback.print_exc()

                error_result = {
                    "task_name": task_name,
                    "permutation_id": perm_id,
                    "task_description": formatted_task,
                    "permutation_values": perm_values,
                    "error": str(e) + "\n" + traceback.format_exc()
                }
                all_results.append(error_result)

                if output_folder:
                    result_file = task_output_folder / f"permutation_{perm_id}.json"
                    with open(result_file, "w") as f:
                        json.dump(error_result, f, indent=2)

                # Update progress bar even on error
                pbar.update(1)

    # Close progress bar
    pbar.close()

    print(f"\nCompleted processing {len(all_results)} task permutations")
    print(f"Total cost: ${cumulative_usage['cost']:.4f}")

    # Aggregate evaluation results and save to eval_results.json
    if output_folder:
        print(f"\nAggregating evaluation results...")
        aggregated_results = aggregate_evaluation_results(output_path)

        eval_results_file = output_path / "eval_results.json"
        with open(eval_results_file, "w") as f:
            json.dump(aggregated_results, f, indent=2)

        print(f"Evaluation results saved to {eval_results_file}")
    return all_results


def main(
    model: str = "gpt-4o",
    with_audits: bool = False,
    output_folder: str = "./agentic_task_results_manual",
    max_steps: int = 20
):
    """
    Run all agentic tasks using manual pipeline and save results.

    Args:
        model: The model to use for solving tasks (default: gpt-4o)
        with_audits: Whether to include audit information (default: False)
        output_folder: Path to output folder where results will be saved (default: ./agentic_task_results_manual)
        max_steps: Maximum number of steps per task (default: 20)
    """
    print(f"Starting manual agentic task solver...")
    print(f"Model: {model}")
    print(f"With Audits: {with_audits}")
    print(f"Output Folder: {output_folder}")
    print(f"Max Steps: {max_steps}")

    asyncio.run(solve_all_agentic_tasks(
        model=model,
        with_audits=with_audits,
        output_folder=output_folder,
        max_steps=max_steps
    ))


if __name__ == "__main__":
    import tyro
    tyro.cli(main)
