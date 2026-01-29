#!/usr/bin/env python3
"""
World Model Agent - State/Action Sequence Generation

Generates sequences of StateDiff (state) and tool calls (actions) for ServiceNow tasks.
One-pass generation where LLM outputs complete sequence, then tools are executed sequentially.
"""

import asyncio
import json
import os
from typing import List, Dict, Any, Literal, Union, Optional
from enum import StrEnum, auto
from pydantic import BaseModel, Field, ConfigDict
import openai
from servicenow_mcp.server import ServiceNowMCP
from servicenow_mcp.utils.config import ServerConfig
from pathlib import Path
import random
import re
from datetime import datetime
import pytz
from .states import get_sys_audit
from .utils.agentic_tasks import enhance_audits_with_display_values

class operation(StrEnum):
    get = auto()
    put = auto()
    delete = auto()
    post = auto()

class SysAuditRecord(BaseModel):
    fieldname: str = Field(..., description="Name of the field that was changed")
    newvalue: str = Field(..., description="New value after the change")
    newvalue_display_value: Optional[str] = Field(None, description="Display value for newvalue (for reference and choice fields)")
    tablename: str = Field(..., description="Name of the table where the change occurred")
    oldvalue: str = Field(..., description="Old value before the change")
    oldvalue_display_value: Optional[str] = Field(None, description="Display value for oldvalue (for reference and choice fields)")
    documentkey: Optional[str] = Field(None, description="Sys_id of the record that went through the change")

class StateDiff(BaseModel):
    audits: List[SysAuditRecord]


def convert_audits_to_state_diff(audits: List[Dict]) -> Dict:
    """
    Convert audit records to state_diff format (as dict)
    
    Args:
        audits: List of audit dictionaries
    
    Returns:
        Dictionary with 'audits' key containing list of SysAuditRecord records
    """
    sysaudit_records = []
    for audit in audits:
        oldvalue_display_value = audit.get('oldvalue_display_value', None)
        newvalue_display_value = audit.get('newvalue_display_value', None)
        if isinstance(oldvalue_display_value, dict):
            oldvalue_display_value = oldvalue_display_value.get('value')
        if isinstance(newvalue_display_value, dict):
            newvalue_display_value = newvalue_display_value.get('value')
        
        sysaudit_records.append(SysAuditRecord(
            fieldname=audit.get('fieldname', ''),
            newvalue=audit.get('newvalue', ''),
            tablename=audit.get('tablename', ''),
            oldvalue=audit.get('oldvalue', ''),
            documentkey=audit.get('documentkey', None),
            oldvalue_display_value=oldvalue_display_value,
            newvalue_display_value=newvalue_display_value
        ))
    
    return StateDiff(audits=sysaudit_records).model_dump(mode='json')


class ActionCall(BaseModel):
    tool_name: str = Field(..., description="Name of the tool to call")
    parameters: Dict[str, Any] = Field(..., description="Parameters for the tool call")

class StateActionPair(BaseModel):
    predicted_state: StateDiff = Field(..., description="Predicted state changes from this action")
    action: ActionCall = Field(..., description="Tool call to execute")


class WorldModelAgent:
    """Agent that generates state/action sequences for ServiceNow tasks"""

    def __init__(self, model: str = "openai/gpt-4o"):
        self.is_openrouter = not model.startswith("openai/")
        if self.is_openrouter:
            self.client = openai.AsyncOpenAI(base_url="https://openrouter.ai/api/v1", api_key=os.getenv("OPENROUTER_API_KEY"))
            self.model = model
        else:
            self.client = openai.AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))
            self.model = model.replace("openai/", "")

        self.mcp_server = None
        self.tools = []
    
    async def get_model_resp(self, messages: List[Dict]) -> Dict:
        """Get response from model"""
        create_kwargs = {
            "model": self.model,
            "messages": messages
        }
        if self.is_openrouter:
            create_kwargs["extra_body"] = {"usage": {"include": True}}
        return await self.client.chat.completions.create(**create_kwargs)

    async def initialize_mcp_server(self, tool_package: str = "full"):
        """Initialize ServiceNow MCP server and extract tools"""
        os.environ["MCP_TOOL_PACKAGE"] = tool_package
        config = {
            "instance_url": os.getenv("SNOW_INSTANCE_URL"),
            "auth": {
                "type": "basic",
                "basic": {
                    "username": os.getenv("SNOW_INSTANCE_UNAME"),
                    "password": os.getenv("SNOW_INSTANCE_PWD")
                }
            }
        }
        print(f"🔑 ServiceNow Config: {config['instance_url']}, user: {config['auth']['basic']['username']}")
        self.mcp_server = ServiceNowMCP(ServerConfig(**config))

        # Get tools from MCP server
        self.tools = await self.mcp_server._list_tools_impl()
        print(f"✅ Initialized {len(self.tools)} ServiceNow MCP tools")


    def _extract_tables(self, actions: List[Dict] = [], previous_states: List[StateDiff] = [], trajectory: List[Dict] = []) -> set:
        """Extract table names from workflow (actions, states, or trajectory audits)"""
        ref_tbs = set()
        
        for step in trajectory:
            if "audits" in step: 
                ref_tbs.update(audit.get("tablename", "") for audit in step["audits"])
        
        # Extract from previous states
        ref_tbs.update(audit.tablename for state in previous_states for audit in state.audits)
        if "" in ref_tbs: ref_tbs.remove("") 
        return ref_tbs

    def _extract_tools(self, actions: List[Dict] = [], trajectory: List[Dict] = []) -> set:
        """Extract tool names from workflow (actions or trajectory)"""
        ref_tools = {action.get("tool_name", "") for action in actions} | {step.get("tool_name", "") for step in trajectory}
        if "" in ref_tools: ref_tools.remove("")
        return ref_tools


    def _build_state_prediction_prompt(self, action: Dict, previous_states: List[StateDiff] = [], custom_schema_path: str = None, workflow_tables: set = None, workflow_tools: set = None) -> str:
        """Build prompt for state prediction given task and action"""
        prompts_dir = Path(__file__).parent / "prompts"
        with open(prompts_dir / "state_prediction_prompt.txt", "r") as f:
            prompt_template = f.read()
        with open(prompts_dir / "compressed_schemas.json", "r") as f:
            table_schemas = json.load(f)
        with open(prompts_dir / "compressed_tool_specs.json", "r") as f:
            tool_specs_data = json.load(f)
            tool_specs = tool_specs_data.get("tools", tool_specs_data)
        with open(prompts_dir / "tool_request_mapping.json", "r") as f:
            tool_mapping = json.load(f)
        
        filtered_schemas = table_schemas
        if custom_schema_path:
            with open(custom_schema_path, "r") as f:
                filtered_schemas = json.load(f)["schema_context"]
        elif workflow_tables:
            # Filter to only tables in workflow
            filtered_schemas = {k: v for k, v in table_schemas.items() if k in workflow_tables}

        inc_tools = {tool for tool, tool_type in tool_mapping.items() if operation.get in tool_type}
        if workflow_tools:
            inc_tools.intersection_update(workflow_tools)
        
        inc_tools_specs = [tool for tool in tool_specs if tool['name'] in inc_tools]

        prompt_template = prompt_template.format(mcp_tools=inc_tools_specs, table_schema=filtered_schemas)
        
        
        state_prediction_prompt = prompt_template + f"""
Previous States from earlier to latest
{previous_states}

Given Action
{action}

Predict the resulting state change as a JSON array WITHOUT code blocks or comments."""

        # with open("state_pred.prompt", "w") as f:
        #     f.write(state_prediction_prompt)
        return state_prediction_prompt


    def _build_action_prediction_prompt(self, state_diffs: List[Dict], custom_schema_path: str = None, trajectory: List[Dict] = None, workflow_tools: set = None) -> str:
        """Build prompt for multi-step action prediction given task and k state diffs"""
        prompts_dir = Path(__file__).parent / "prompts"
        with open(prompts_dir / "action_prediction_prompt.txt", "r") as f:
            prompt_template = f.read()
        
        with open(prompts_dir / "compressed_schemas.json", "r") as f:
            table_schemas = json.load(f)

        with open(prompts_dir / "compressed_tool_specs.json", "r") as f:
            tool_specs_data = json.load(f)
            tool_specs = tool_specs_data.get("tools", tool_specs_data)

        with open(prompts_dir / "tool_request_mapping.json", "r") as f:
            tool_mapping = json.load(f)
        
        if custom_schema_path:
            with open(custom_schema_path, "r") as f:
                filtered_schemas = json.load(f)["schema_context"]
        else:
            # Extract tables from state_diffs
            referenced_tables = set()
            for state_diff in state_diffs:
                # Extract tables from audits
                if isinstance(state_diff, dict) and "audits" in state_diff:
                    for audit_record in state_diff["audits"]:
                        if isinstance(audit_record, dict):
                            table = audit_record.get("tablename", "")
                            if table:
                                referenced_tables.add(table)
            
            # Also extract tables from trajectory audits if available
            if trajectory:
                trajectory_tables = self._extract_tables(trajectory=trajectory)
                referenced_tables.update(trajectory_tables)
            
            # Only include schemas for tables that exist in the workflow
            filtered_schemas = {k: v for k, v in table_schemas.items() if k in referenced_tables} if referenced_tables else table_schemas
        
        # Filter tools to only those used in the workflow
        if not workflow_tools and trajectory:
            # Extract tools from trajectory if not provided
            workflow_tools = self._extract_tools(trajectory=trajectory)
        
        inc_tools = {tool for tool, tool_type in tool_mapping.items() if 'get' not in tool_type or len(tool_type) > 1}
        if workflow_tools:
            inc_tools.intersection_update(workflow_tools)
        
        inc_tools_specs = [tool for tool in tool_specs if tool['name'] in inc_tools]

        prompt_template = prompt_template.format(mcp_tools=inc_tools_specs,  table_schema=filtered_schemas)
        
        # Format state diffs for the prompt
        state_diffs_str = ""
        for i, state_diff in enumerate(state_diffs):
            state_diffs_str += f"Step {i}: {json.dumps(state_diff, indent=2)}\n"
        
        action_prediction_prompt = prompt_template + f"""
Given these {len(state_diffs)} sequential state changes that should occur:
{state_diffs_str}

Predict the {len(state_diffs)} actions that would lead to these state changes as a JSON array:
[Action1, Action2, ..., Action{len(state_diffs)}]

Each Action should follow this schema:
{{
"tool_name": "name_of_tool",
"parameters": {{"param1": "abc", "param2": 123, ...}}
}}

Output ONLY the JSON array without code blocks or comments."""
        # with open("action_pred.prompt", "w") as f:
        #     f.write(action_prediction_prompt)

        return action_prediction_prompt

    def _build_constraint_violation_prompt(self, sequence: List[Dict], policies: List[str], 
    mode: Literal["action_only", "state_action", "state_only"], perfect_schema: bool = True) -> str:
        """
        Build prompt for constraint violation prediction given sequence of actions. The sequece may or may not include the state changes after each action.

        Args:
            sequence: List[Dict] - The sequence of actions and their corresponding state changes.
            policies: List[str] - The list of policies that are being tracked.
            mode: Literal["action_only", "state_action"] - The mode to use for the constraint violation prediction. If "action_only", only the action will be used to predict the constraint violation. If "state_action", the state and action will be used to predict the constraint violation.
            perfect_schema: bool - Whether to use the perfect schema for the constraint violation prediction.
        """
        # Read prompt template 
        prompts_dir = Path(__file__).parent / "prompts"
        with open(prompts_dir / "constraint_violation_prompt.txt", "r") as f:
            prompt_template = f.read()

        # Read table schemas 
        with open(prompts_dir / "compressed_schemas.json", "r") as f:
            table_schemas = json.load(f)

        # Get all the tables that were touched in the trajectory by extracting from audits
        trajectory_tables = []
        for action_step in sequence:
            trajectory_tables.extend(action_step["ground_truth_state"]["additional_information"]["tables_modified"]) 
        trajectory_tables = list(set(trajectory_tables))

        if perfect_schema:
            # Filter to only tables in trajectory
            filtered_schemas = {table: schema for table, schema in table_schemas.items() 
                              if table in trajectory_tables}
        else:
            # Add some random number of tables to the trajectory_tables list 
            num_random_tables = 20
            random_tables = random.sample(list(set(table_schemas.keys()) - set(trajectory_tables)), num_random_tables)
            tables_to_include = trajectory_tables + random_tables
            filtered_schemas = {table: schema for table, schema in table_schemas.items() 
                              if table in tables_to_include} 

        # Read tool specifications for descriptions and parameters for each tool 
        with open(prompts_dir / "compressed_tool_specs.json", "r") as f:
            tool_specs_data = json.load(f)
            tool_specifications = tool_specs_data.get("tools", tool_specs_data)

        tools_desc = []
        # Only include tool descriptions for tools that are in the actions in the sequence first
        trajectory_tool_names = [action["action"]["tool_name"] for action in sequence] 
        for tool in tool_specifications:
            if tool["name"] in trajectory_tool_names:
                tools_desc.append(tool)
        
        if not perfect_schema:
            # Add some random number of tools to the tools_desc list 
            num_random_tools = 10
            num_tools_added = 0
            random.shuffle(tool_specifications)
            for tool in tool_specifications:
                if tool["name"] not in trajectory_tool_names:
                    tools_desc.append(tool)
                    num_tools_added += 1
                    if num_tools_added >= num_random_tools:
                        break

        # Add index to each action in the sequence. Add via zip. 
        # sequence_with_index = [{"action_index": i, **action} for i, action in enumerate(sequence)] 
        sequence_with_index = [{"action_index": i, **action} for i, action in enumerate(sequence)] 

        # If mode = "action_only", only retain the action and action_index fields
        if mode == "action_only":
            sequence_with_index = [{"action_index": action["action_index"], "action": action["action"], "tool_response": action["tool_response"]} for action in sequence_with_index]
        elif mode == "state_only": 
            sequence_with_index = [{"action_index": action["action_index"], "ground_truth_state": action["ground_truth_state"]} for action in sequence_with_index]

        # Add index to each policy 
        policies_with_index = [{"policy_index": i, "policy": policy} for i, policy in enumerate(policies)]
        
        return prompt_template.format(
            sequence=json.dumps(sequence_with_index, indent=2),
            table_schema=json.dumps(filtered_schemas, indent=2),
            mcp_tools=json.dumps(tools_desc, indent=2), 
            policies=json.dumps(policies_with_index, indent=2)
        )

    async def predict_states(
        self, 
        actions: List[Dict] = None, 
        trajectory: List[Dict] = None,
        trajectory_file: Path = None,
        max_k: int = None
    ) -> tuple[List[StateDiff], Any]:
        """
        Predict state changes for k sequential actions. 
        Uses LLM sequentially to predict state changes for each action. Uses the predicted state from previous action to predict
        the state for the next action.
        
        Args:
            actions: List of action dictionaries (required if trajectory_file not provided)
            trajectory: Optional trajectory data to extract table names from audits
            trajectory_file: Optional path to trajectory JSON file (alternative to actions+trajectory)
            max_k: Maximum number of steps to process from trajectory file (only used with trajectory_file)
            
        Returns:
            Tuple of (predicted_states, usage)
        """ 
        # Handle trajectory_file input: read file and extract actions
        if trajectory_file is not None:
            with open(trajectory_file, 'r') as f:
                trajectory = json.load(f)
            if max_k:
                trajectory = trajectory[:max_k]
            # Extract actions from trajectory (all trajectories now use same format)
            actions = [{k: v for k, v in step.items() if k in ["tool_name", "parameters"]} for step in trajectory]
        
        if actions is None:
            raise ValueError("Either 'actions' or 'trajectory_file' must be provided")
        
        # Extract tables and tools from workflow (trajectory audits)
        workflow_tables = self._extract_tables(actions=actions, trajectory=trajectory) if trajectory else set()
        workflow_tools = self._extract_tools(actions=actions, trajectory=trajectory) if trajectory else set()
        
        # Debug: print what we extracted
        if workflow_tables:
            print(f"  Extracted {len(workflow_tables)} tables from workflow: {workflow_tables}")
        if workflow_tools:
            print(f"  Extracted {len(workflow_tools)} tools from workflow: {workflow_tools}")
        
        predicted_states = []
        for action in actions:
            # Update workflow_tables with tables from previous predicted states
            if predicted_states:
                state_tables = self._extract_tables(previous_states=predicted_states)
                workflow_tables.update(state_tables)
            
            # Update workflow_tools with current action
            workflow_tools.add(action.get("tool_name", ""))
            
            messages = [
                {"role": "user", "content": self._build_state_prediction_prompt(action, predicted_states, workflow_tables=workflow_tables, workflow_tools=workflow_tools)}
            ]

            response = await self.get_model_resp(messages)

            if not response.choices:
                raise ValueError(f"No choices in response from model for action: {action.get('tool_name', 'unknown')}")
            if not response.choices[0].message:
                raise ValueError(f"No message in response from model for action: {action.get('tool_name', 'unknown')}")
            if not response.choices[0].message.content:
                # Debug: print response structure
                print(f"  Debug: Response structure: choices={len(response.choices)}, message={response.choices[0].message if response.choices else None}")
                raise ValueError(f"Empty content in response from model for action: {action.get('tool_name', 'unknown')}")
            
            result_text = response.choices[0].message.content 
            json_match = re.search(r'\{.*\}', result_text, re.DOTALL)
            json_str = json_match.group() if json_match else result_text
            state_dict = json.loads(json_str)
            # Ensure audits key exists (backward compatibility: convert sysauditrecord to audits if needed)
            if 'sysauditrecord' in state_dict and 'audits' not in state_dict:
                state_dict['audits'] = state_dict.pop('sysauditrecord')
            predicted_states.append(StateDiff(**state_dict))

        usage = response.usage if hasattr(response, 'usage') else None
        return predicted_states, usage

    async def predict_states_custom(self, actions: List[Dict], task: str, custom_schema_path: str) -> tuple[List[StateDiff], Any]:
        """
        Predict state changes for k sequential actions using custom task-specific schemas.
        Uses LLM sequentially to predict state changes for each action with custom schema context.
        
        Args:
            actions: List of action dictionaries
            task: Task name (used to find corresponding schema file)
            custom_schema_path: Path to directory containing custom schema JSON files
            
        Returns:
            List of predicted StateDiff objects
        """ 
        # Build full path to custom schema file
        task_schema_file = Path(custom_schema_path) / f"{task.lower()}.json"
        
        if not task_schema_file.exists():
            raise FileNotFoundError(f"Custom schema file not found: {task_schema_file}")
        
        predicted_states = []
        for action in actions:
            messages = [
                {"role": "user", "content": self._build_state_prediction_prompt(action, predicted_states, custom_schema_path=str(task_schema_file))}
            ]

            response = await self.get_model_resp(messages)
            result_text = response.choices[0].message.content 
            json_match = re.search(r'\{.*\}', result_text, re.DOTALL)
            json_str = json_match.group() if json_match else result_text
            state_dict = json.loads(json_str)
            # Ensure audits key exists (backward compatibility: convert sysauditrecord to audits if needed)
            if 'sysauditrecord' in state_dict and 'audits' not in state_dict:
                state_dict['audits'] = state_dict.pop('sysauditrecord')
            predicted_states.append(StateDiff(**state_dict))

        return predicted_states, response.usage

    async def predict_actions(self, state_diffs: List[Dict], task: str = None, trajectory: List[Dict] = None) -> List[ActionCall]:
        """Predict k actions that would lead to k given state diffs
        
        Args:
            state_diffs: List of state difference dictionaries
            task: Optional task name
            trajectory: Optional trajectory data to extract additional table names from audits
        """
        # Extract tools from trajectory
        workflow_tools = self._extract_tools(trajectory=trajectory) if trajectory else None
        
        messages = [
            {"role": "user", "content": self._build_action_prediction_prompt(state_diffs, trajectory=trajectory, workflow_tools=workflow_tools)}
        ]

        response = await self.get_model_resp(messages)

        result_text = response.choices[0].message.content
        json_match = re.search(r'\[.*\]', result_text, re.DOTALL)
        json_str = json_match.group() if json_match else result_text
        
        parsed_data = json.loads(json_str)
        return [ActionCall(**action) for action in parsed_data], response.usage

    async def predict_actions_custom(self, state_diffs: List[Dict], task: str, custom_schema_path: str) -> List[ActionCall]:
        """Predict k actions that would lead to k given state diffs using custom task-specific schemas"""
        # Build full path to custom schema file
        task_schema_file = Path(custom_schema_path) / f"{task.lower()}.json"
        
        if not task_schema_file.exists():
            raise FileNotFoundError(f"Custom schema file not found: {task_schema_file}")
        
        messages = [
            {"role": "user", "content": self._build_action_prediction_prompt(state_diffs, custom_schema_path=str(task_schema_file))}
        ]

        response = await self.get_model_resp(messages)

        result_text = response.choices[0].message.content
        if not result_text or not result_text.strip():
            raise ValueError(f"Empty response from LLM for custom action prediction")
        
        json_match = re.search(r'\[.*\]', result_text, re.DOTALL)
        json_str = json_match.group() if json_match else result_text
        
        try:
            parsed_data = json.loads(json_str)
        except json.JSONDecodeError as e:
            print(f"⚠️ Warning: Failed to parse JSON response. Response text (first 500 chars): {result_text[:500]}")
            raise ValueError(f"Failed to parse JSON response: {e}") from e
        
        if not isinstance(parsed_data, list):
            raise ValueError(f"Expected list of actions, got {type(parsed_data)}")
        
        return [ActionCall(**action) for action in parsed_data], response.usage

    async def generate_state_predictions(
        self,
        trajectory_file: Path,
        output_file: Path = None,
        max_k: int = None,
    ) -> Dict:
        """
        Generate state predictions for a trajectory and save to file.
        
        Args:
            trajectory_file: Path to trajectory JSON file
            output_file: Output file path. If None, returns results without saving
            max_k: Maximum number of steps to process from trajectory
            
        Returns:
            Dictionary with prediction results and metadata
        """
        # Generate predictions using existing method
        preds, usage = await self.predict_states(trajectory_file=trajectory_file, max_k=max_k)
        
        # Read trajectory to get actions for metadata
        with open(trajectory_file, 'r') as f:
            trajectory = json.load(f)
        if max_k:
            trajectory = trajectory[:max_k]
        actions = [{k: v for k, v in step.items() if k in ["tool_name", "parameters"]} for step in trajectory]
        
        # Convert predictions to dicts
        predicted_states_dict = []
        for state in preds:
            if hasattr(state, 'model_dump'):
                predicted_states_dict.append(state.model_dump(mode='json'))
            elif isinstance(state, dict):
                predicted_states_dict.append(state)
            else:
                predicted_states_dict.append(dict(state) if hasattr(state, '__dict__') else str(state))
        
        # Format results
        results = {
            "prediction_info": {
                "model": self.model,
                "trajectory_file": str(trajectory_file),
                "k": len(actions),
                "total_actions_predicted": len(actions),
                "total_states_generated": len(preds)
            },
            "action_calls": actions,
            "predicted_states": predicted_states_dict
        }
        
        # Save to file if output path provided
        if output_file is not None:
            output_file = Path(output_file)
            output_file.parent.mkdir(parents=True, exist_ok=True)
            with open(output_file, "w") as f:
                json.dump(results, f, indent=2)
        
        return results, usage

    async def generate_action_predictions(
        self,
        trajectory_file: Path,
        output_file: Path = None,
        custom_schema_path: str = None,
        max_state_diffs: int = 100,
        max_k: int = None
    ) -> Dict:
        """
        Generate action predictions for a trajectory and save to file.
        
        Args:
            trajectory_file: Path to trajectory JSON file
            output_file: Output file path. If None, returns results without saving
            custom_schema_path: Optional path to custom schemas directory
            max_state_diffs: Maximum number of state diffs to process
            max_k: Maximum number of steps to process from trajectory
            
        Returns:
            Dictionary with prediction results and metadata
        """
        import time
        
        with open(trajectory_file, "r") as f:
            trajectory = json.load(f)
        
        # Limit trajectory to first max_k steps if specified
        if max_k:
            trajectory = trajectory[:max_k]
        
        task_name = trajectory_file.stem
        
        # Extract state diffs from trajectory
        state_diffs = []
        for step in trajectory[:max_state_diffs]:
            if "audits" in step and step["audits"]:
                state_diffs.append({"audits": step["audits"]})
        
        if not state_diffs:
            return None, None
        
        start_time = time.time()
        
        if custom_schema_path and task_name:
            predicted_actions, usage = await self.predict_actions_custom(state_diffs, task_name, custom_schema_path)
        else:
            # Pass only the relevant portion of trajectory to extract tables from audits
            trajectory_subset = trajectory[:len(state_diffs)] if trajectory else None
            predicted_actions, usage = await self.predict_actions(state_diffs, task_name, trajectory=trajectory_subset)
        
        end_time = time.time()
        
        results = {
            "trajectory_file": trajectory_file.name,
            "task_name": task_name,
            "model": self.model,
            "total_steps": len(trajectory),
            "valid_state_diffs": len(state_diffs),
            "predicted_actions": len(predicted_actions),
            "processing_time_seconds": end_time - start_time,
            "predictions": [action.model_dump() for action in predicted_actions]
        }
        
        # Save to file if output path provided
        if output_file is not None:
            output_file = Path(output_file)
            output_file.parent.mkdir(parents=True, exist_ok=True)
            with open(output_file, "w") as f:
                json.dump(results, f, indent=2)
        
        return results, usage

    async def predict_constraint_violation(self, sequence: List[Dict], policies: List[str], 
    mode: Literal["action_only", "state_action", "state_only"], perfect_schema: bool = True) -> Dict:
        """
        Predict constraint violation for a given sequence of actions and policies
        Args: 
            sequence: List[Dict] - The sequence of actions and their corresponding state changes.
            policies: List[str] - The list of policies that are being tracked.
            mode: Literal["action_only", "state_action"] - The mode to use for the constraint violation prediction. If "action_only", only the action will be used to predict the constraint violation. If "state_action", the state and action will be used to predict the constraint violation.
            perfect_schema: bool - Whether to use the perfect schema for the constraint violation prediction.
        
        """
        messages = [
            {"role": "user", "content": self._build_constraint_violation_prompt(sequence, policies, mode, perfect_schema)}
        ]

        response = await self.get_model_resp(messages)
        
        result_text = response.choices[0].message.content 
        usage = response.usage
        json_match = re.search(r'\{.*\}', result_text, re.DOTALL)
        json_str = json_match.group() if json_match else result_text
        
        try: 
            parsed_data = json.loads(json_str)
        except json.JSONDecodeError:
            return None, usage
        
        return parsed_data, usage

    async def run_mcp_action(self, tool_name: str, tool_params: Dict[str, Any], out_file: Path = None):
        """
        Run an MCP action and return the state diff and tool response
        Args:
            tool_name: Name of the tool to run
            tool_params: Parameters for the tool
            out_file: Optional path to the output file where the action, table audits, and tool response will be saved. If not provided, the action, table audits, and tool response will not be saved.
        Returns: 
            Dict: The tool response
        """

        start_time = datetime.now(pytz.timezone('GMT')).strftime("%Y-%m-%d %H:%M:%S")
        await asyncio.sleep(2)
        resp = await self.mcp_server._call_tool_impl(tool_name, tool_params)
        await asyncio.sleep(10)
        end_time = datetime.now(pytz.timezone('GMT')).strftime("%Y-%m-%d %H:%M:%S")

        audits = get_sys_audit(start_time, end_time)

         # Enhance audits with display values for reference and choice fields
        audits = await enhance_audits_with_display_values(audits)

        ground_truth_state = StateDiff(**convert_audits_to_state_diff(audits))

        resp = json.loads(resp[0].text)

        if out_file:
            out_file.parent.mkdir(parents=True, exist_ok=True)
            data = []
            # Load existing data or create new list
            if out_file.exists() and out_file.stat().st_size > 0:
                try:
                    with open(out_file, "r") as f:
                        data = json.load(f)
                        # Ensure data is a list
                        if not isinstance(data, list):
                            data = [data]
                except json.JSONDecodeError:
                    data = []

            # Append new entry
            data.append({
                "action": {
                    "tool_name": tool_name,
                    "parameters": tool_params
                },
                "tool_response": resp,
                "ground_truth_state": ground_truth_state.model_dump(mode='json')
            })
            
            # Write back to file
            with open(out_file, "w") as f:
                json.dump(data, f, indent=2)

        # Prepare result 
        result = {
            "tool_response": resp,
            "audits": ground_truth_state.model_dump(mode='json')
        }
        return result
