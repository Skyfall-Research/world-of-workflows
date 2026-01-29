import json
import random
import argparse
import os
import sys
import re
import asyncio
from pathlib import Path
from typing import Dict, List, Set, Any, Optional
import networkx as nx
from collections import Counter
import openai
from dotenv import load_dotenv

# Add servicenow-mcp submodule to Python path
script_dir = Path(__file__).parent
# Go up from: src/wow/environment/sampling -> src/wow/environment -> src/wow -> src -> project_root
project_root = script_dir.parent.parent.parent.parent
servicenow_mcp_src = project_root / "submodules" / "servicenow-mcp" / "src"
if str(servicenow_mcp_src) not in sys.path:
    sys.path.insert(0, str(servicenow_mcp_src))

from servicenow_mcp.server import ServiceNowMCP
from servicenow_mcp.utils.config import ServerConfig

# Load environment variables
load_dotenv()


def load_tool_graph(tool_graph_path: Path) -> Dict[str, Any]:
    """Load the tool graph JSON file."""
    with open(tool_graph_path, "r") as f:
        return json.load(f)


def load_table_schemas(schemas_path: Path, unique_tables_path: Path) -> Dict[str, Any]:
    """Load and filter table schemas based on unique tables list."""
    with open(schemas_path, "r") as f:
        all_schemas = json.load(f)
    
    with open(unique_tables_path, "r") as f:
        unique_tables = json.load(f)
    
    # Filter schemas to only include unique tables
    filtered_schemas = {
        table: schema for table, schema in all_schemas.items() 
        if table in unique_tables
    }
    
    return filtered_schemas


def load_tool_specifications(tool_specs_path: Path) -> List[Dict[str, Any]]:
    """Load MCP tool specifications."""
    with open(tool_specs_path, "r") as f:
        tool_specs = json.load(f)
    # Handle various wrapped formats
    if isinstance(tool_specs, dict):
        if "tool_specifications" in tool_specs:
            return tool_specs["tool_specifications"]
        if "tools" in tool_specs:
            return tool_specs["tools"]
    return tool_specs


def build_table_to_tools_mapping(tool_graph: Dict[str, Any]) -> Dict[str, List[str]]:
    """Build a mapping from table names to tools that output that table."""
    table_to_tools = {}
    for tool_name, tool_data in tool_graph.items():
        output_table = tool_data.get("output", "")
        if output_table:  # Skip tools with no output (e.g., delete operations)
            if output_table not in table_to_tools:
                table_to_tools[output_table] = []
            table_to_tools[output_table].append(tool_name)
    return table_to_tools


def backtrack_dependencies(
    tool_name: str,
    tool_graph: Dict[str, Any],
    table_to_tools: Dict[str, List[str]],
    tool_calls: Counter[str, int],
    opt_prob: float,
    available_tables: Set[str],
    max_calls: int = 2
):
    """
    Backtrack all required prerequisite inputs for a tool.
    
    Args:
        tool_name: The tool to backtrack dependencies for
        tool_graph: The tool graph dictionary
        table_to_tools: Mapping from table names to tools that output them
        tool_calls: Dictionary tracking how many times each tool has been called
        opt_prob: Probability of including each optional parameter
        available_tables: Set of tables already available in this backtracking path (to avoid cycles)
        max_calls: Maximum number of times a tool can be called
    
    Returns:
        Tuple of (workflow_calls, tool_calls, available_tables) or None if dependencies can't be satisfied
    """
    if tool_name not in tool_graph or tool_calls.get(tool_name, 0) >= max_calls:
        return None
    
    tool_calls[tool_name] += 1
    req_refs = set(tool_graph[tool_name].get("mandatory_reference_inputs", []))
    opt_refs = tool_graph[tool_name].get("optional_reference_inputs", [])
    all_refs = req_refs | set(x for x in opt_refs if random.random() < opt_prob and x in table_to_tools)
    mis_refs = all_refs.difference(available_tables)
    
    # Get the output table for this tool
    output_table = tool_graph[tool_name].get("output", "")
    
    if not mis_refs:
        # All dependencies satisfied, add this tool's output to available tables
        if output_table:
            available_tables.add(output_table)
        return [tool_name], tool_calls, available_tables
    
    # print(tool_name, "missing refs", mis_refs)

    workflow_calls = []
    for ref in mis_refs:
        ref_table = ref.split(".")[0] if "." in ref else ref
        # Filter tools that can provide this table and haven't exceeded max_calls
        if ref_table not in table_to_tools:
            if ref in req_refs:
                return None  # Required reference can't be satisfied
            continue
            
        tools = [x for x in table_to_tools[ref_table] if tool_calls.get(x, 0) < max_calls]
        random.shuffle(tools)
        for tool in tools:
            # Make copies to avoid mutating shared state during recursion
            tool_calls_copy = Counter(tool_calls)
            available_tables_copy = set(available_tables)
            
            result = backtrack_dependencies(tool, tool_graph, table_to_tools, tool_calls_copy, opt_prob, available_tables_copy, max_calls)
            if result is None:
                continue
            
            new_workflow_calls, new_tool_calls, new_available_tables = result
            # Update the shared state
            tool_calls.update(new_tool_calls)
            available_tables |= new_available_tables
            workflow_calls.extend(new_workflow_calls)
            break
        
        else:
            if ref in req_refs:
                return None  # Required reference can't be satisfied

    # Add this tool's output to available tables
    if output_table:
        available_tables.add(output_table)
    
    return workflow_calls + [tool_name], tool_calls, available_tables


def sample_workflow_from_graph(
    tool_graph_path: Optional[Path] = None,
    dependency_graph_path: Optional[Path] = None,
    opt_prob: float = 0.1,
    max_calls_per_tool: int = 2,
    seed: Optional[int] = None
) -> Dict[str, Any]:
    """
    Sample a random workflow from the dependency graph.
    
    Args:
        tool_graph_path: Path to tool_graph.json. If None, uses default location.
        dependency_graph_path: Path to dependency graph JSON. If None, creates it from tool_graph.
        optional_param_prob: Probability of including each optional parameter (default 0.1)
        max_calls_per_tool: Maximum number of times each tool can be called (default 2)
        seed: Random seed for reproducibility
    
    Returns:
        Dictionary containing:
        - 'workflow': List of tool calls with their parameters
        - 'target_tool': The randomly sampled target tool
        - 'tool_calls': List of tuples (tool_name, mandatory_params, optional_params)
    """
    if seed is not None:
        random.seed(seed)
    
    # Set default paths
    if tool_graph_path is None:
        tool_graph_path = Path(__file__).parent.parent / "tools" / "artifacts" / "tool_graph.json"
    
    # Load tool graph
    tool_graph = load_tool_graph(tool_graph_path)
    
    # Build table to tools mapping
    table_to_tools = build_table_to_tools_mapping(tool_graph)
    
    # Sample a random tool - try multiple tools if one fails
    available_tools = [x for x in tool_graph.keys() if len(tool_graph[x].get("mandatory_reference_inputs", [])) > 0]
    if not available_tools:
        raise ValueError("No tools available in the tool graph")
    
    # Try up to 10 different tools to find one that works
    max_attempts = min(10, len(available_tools))
    ret = None
    tried_tools = set()
    
    for attempt in range(max_attempts):
        # Get tools we haven't tried yet
        remaining = [t for t in available_tools if t not in tried_tools]
        if not remaining:
            break
            
        target_tool = random.choice(remaining)
        tried_tools.add(target_tool)
        
        # Backtrack dependencies
        ret = backtrack_dependencies(
            target_tool,
            tool_graph,
            table_to_tools,
            Counter(),
            opt_prob,
            set(),
            max_calls_per_tool
        )
        
        if ret:
            break
    
    if not ret:
        raise ValueError(f"No workflow found after trying {len(tried_tools)} different tools: {sorted(tried_tools)}")
    
    # add some random tool calls to the workflow if it is too short
    workflow, tool_calls, available_tables = ret
    
    if len(workflow) < 10:
        # Filter out tools that have already been called
        remaining_tools = set(available_tools).difference(tool_calls.keys())
        
        if remaining_tools:
            # Try up to 5 different tools to extend the workflow
            for attempt in range(5):
                target_tool = random.choice(list(remaining_tools))
                ret = backtrack_dependencies(
                    target_tool,
                    tool_graph,
                    table_to_tools,
                    Counter(tool_calls),  # Make a copy to avoid mutating
                    opt_prob,
                    set(available_tables),  # Make a copy
                    max_calls_per_tool
                )
                if ret:
                    new_workflow, new_tool_calls, new_available_tables = ret
                    workflow.extend(new_workflow)
                    tool_calls.update(new_tool_calls)
                    available_tables |= new_available_tables
                    break
                # Remove failed tool from remaining options
                remaining_tools.discard(target_tool)
                if not remaining_tools:
                    break

    return workflow


async def initialize_mcp_server() -> ServiceNowMCP:
    """Initialize the ServiceNow MCP server with the 'full' tool package."""
    os.environ["MCP_TOOL_PACKAGE"] = "full"
    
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
    
    if not config["instance_url"] or not config["auth"]["basic"]["username"]:
        raise ValueError(
            "SNOW_INSTANCE_URL, SNOW_INSTANCE_UNAME, and SNOW_INSTANCE_PWD "
            "environment variables must be set"
        )
    
    print(f"🔑 Initializing MCP server: {config['instance_url']}, user: {config['auth']['basic']['username']}")
    server_config = ServerConfig(**config)
    mcp_server = ServiceNowMCP(server_config)
    
    # Get tools from MCP server
    tools_response = await mcp_server._list_tools_impl()
    print(f"✅ Initialized MCP server with {len(tools_response)} tools")
    
    return mcp_server


async def execute_tool_call(
    mcp_server: ServiceNowMCP,
    tool_name: str,
    parameters: Dict[str, Any]
) -> str:
    """Execute a tool call via MCP and return the response as a string."""
    try:
        response = await mcp_server._call_tool_impl(tool_name, parameters)
        # Response is a list of TextContent objects
        if response and len(response) > 0:
            return response[0].text
        return "No response"
    except Exception as e:
        error_msg = f"Error executing tool {tool_name}: {str(e)}"
        print(f"⚠️ {error_msg}")
        return json.dumps({"error": error_msg})


def extract_ids_from_response(response_text: str, tool_name: str) -> Dict[str, str]:
    """Extract relevant IDs from MCP tool response."""
    ids = {}
    try:
        response_obj = json.loads(response_text)
        
        # Common ID fields to extract
        id_fields = [
            "sys_id", "sysId", "sysid",
            "incident_id", "incidentId", "incident_number", "number",
            "change_id", "changeId", "change_number",
            "article_id", "articleId", "kb_knowledge",
            "knowledge_base", "kb_knowledge_base",
            "category", "category_id", "kb_category",
            "asset_id", "assetId", "asset_tag",
            "user_id", "userId", "user_name",
            "group_id", "groupId", "sys_user_group",
            "catalog_item_id", "item_id", "sc_cat_item",
            "changeset_id", "sys_update_set"
        ]
        
        # Recursively search for ID fields
        def find_ids(obj, path=""):
            if isinstance(obj, dict):
                for key, value in obj.items():
                    current_path = f"{path}.{key}" if path else key
                    if any(id_field in key.lower() for id_field in id_fields):
                        # Store the ID with a descriptive key
                        id_key = key.lower().replace("_", "")
                        ids[id_key] = value
                    find_ids(value, current_path)
            elif isinstance(obj, list):
                for item in obj:
                    find_ids(item, path)
        
        find_ids(response_obj)
        
        # Also try to extract from result field if present
        if isinstance(response_obj, dict):
            result = response_obj.get("result", {})
            if isinstance(result, dict):
                for key, value in result.items():
                    if any(id_field in key.lower() for id_field in id_fields):
                        id_key = key.lower().replace("_", "")
                        ids[id_key] = value
        
    except (json.JSONDecodeError, TypeError):
        # If response is not JSON, try to extract IDs from text
        # Look for patterns like "sys_id": "abc123" or "number": "INC0012345"
        id_patterns = [
            r'"sys_id"\s*:\s*"([^"]+)"',
            r'"number"\s*:\s*"([^"]+)"',
            r'"incident_id"\s*:\s*"([^"]+)"',
            r'"article_id"\s*:\s*"([^"]+)"',
        ]
        for pattern in id_patterns:
            matches = re.findall(pattern, response_text)
            if matches:
                ids["sysid"] = matches[0]
                break
    
    return ids


def get_valid_catalog_item_sys_ids() -> Dict[str, str]:
    """Get valid catalog item sys_ids from the hardcoded list in config.py."""
    return {
        '774906834fbb4200086eeed18110c737': 'Developer Laptop (Mac)',
        'e8d5f2f29792cd1021983d1e6253af31': 'iPad mini',
        'c3b9cbf29716cd1021983d1e6253afad': 'iPad pro',
        'e212a942c0a80165008313c59764eea1': 'Sales Laptop',
        '04b7e94b4f7b4200086eeed18110c7fd': 'Standard Laptop',
        '4a17d6a3ff133100ba13ffffffffffe7': 'Apple Watch',
        '2ab7077237153000158bbfc8bcbe5da9': 'Apple MacBook Pro 15',
        '3cecd2350a0a0a6a013a3a35a5e41c07': 'Development Laptop (PC)',
        '10f110aec611227601fbe1841e7e417c': 'Loaner Laptop'
    }


def replace_references_in_parameters(
    parameters: Dict[str, Any],
    step_number: int,
    previous_responses: List[Dict[str, Any]],
    tool_name: str = ""
) -> Dict[str, Any]:
    """Replace REF_TO_STEP_X placeholders with actual IDs from previous responses."""
    updated_params = {}
    
    # For order_catalog_item, validate catalog item parameters
    valid_catalog_items = None
    if tool_name == "order_catalog_item":
        valid_catalog_items = get_valid_catalog_item_sys_ids()
    
    for key, value in parameters.items():
        # Validate direct catalog item parameters for order_catalog_item
        if tool_name == "order_catalog_item" and valid_catalog_items:
            param_key_lower = key.lower()
            if ("item" in param_key_lower or "catalog_item" in param_key_lower) and isinstance(value, str):
                if value not in valid_catalog_items:
                    print(f"  ⚠️ Invalid catalog item sys_id '{value}' for {key}. Using a valid one instead.")
                    value = random.choice(list(valid_catalog_items.keys()))
                    print(f"  ✓ Replaced with valid catalog item '{value}' ({valid_catalog_items[value]})")
        
        if isinstance(value, str) and value.startswith("REF_TO_STEP_"):
            # Extract step number from reference
            try:
                ref_step = int(value.replace("REF_TO_STEP_", ""))
                if 1 <= ref_step <= len(previous_responses):
                    # Get the response for that step
                    ref_response = previous_responses[ref_step - 1]
                    response_text = ref_response.get("response", "")
                    
                    # Extract IDs from the response
                    ids = extract_ids_from_response(response_text, ref_response.get("tool_name", ""))
                    
                    # Try to find the appropriate ID based on the parameter name
                    param_key_lower = key.lower()
                    
                    # Map parameter names to likely ID fields
                    if "incident" in param_key_lower:
                        id_value = ids.get("incidentid") or ids.get("number") or ids.get("sysid")
                    elif "article" in param_key_lower:
                        id_value = ids.get("articleid") or ids.get("kbknowledge") or ids.get("sysid")
                    elif "knowledge_base" in param_key_lower or "kb_knowledge_base" in param_key_lower:
                        id_value = ids.get("knowledgebase") or ids.get("kbknowledgebase") or ids.get("sysid")
                    elif "category" in param_key_lower or "kb_category" in param_key_lower:
                        id_value = ids.get("category") or ids.get("categoryid") or ids.get("kbcategory") or ids.get("sysid")
                    elif "asset" in param_key_lower:
                        id_value = ids.get("assetid") or ids.get("assettag") or ids.get("sysid")
                    elif "change" in param_key_lower:
                        id_value = ids.get("changeid") or ids.get("changenumber") or ids.get("sysid")
                    elif "user" in param_key_lower:
                        id_value = ids.get("userid") or ids.get("username") or ids.get("sysid")
                    elif "group" in param_key_lower:
                        id_value = ids.get("groupid") or ids.get("sysusergroup") or ids.get("sysid")
                    elif "catalog_item" in param_key_lower or "item" in param_key_lower:
                        id_value = ids.get("catalogitemid") or ids.get("itemid") or ids.get("sccatitem") or ids.get("sysid")
                        
                        # For order_catalog_item, validate that the catalog item sys_id is in the allowed list
                        if tool_name == "order_catalog_item" and id_value:
                            valid_catalog_items = get_valid_catalog_item_sys_ids()
                            if id_value not in valid_catalog_items:
                                print(f"  ⚠️ Invalid catalog item sys_id '{id_value}' for order_catalog_item. Using a valid one instead.")
                                # Use a random valid catalog item instead
                                id_value = random.choice(list(valid_catalog_items.keys()))
                                print(f"  ✓ Replaced with valid catalog item '{id_value}' ({valid_catalog_items[id_value]})")
                    else:
                        # Default: try to use sys_id
                        id_value = ids.get("sysid") or ids.get("number")
                    
                    if id_value:
                        updated_params[key] = id_value
                        print(f"  ✓ Replaced {key}='{value}' with '{id_value}' from step {ref_step}")
                    else:
                        # Keep the reference if we couldn't find an ID
                        updated_params[key] = value
                        print(f"  ⚠️ Could not find ID for {key}='{value}' in step {ref_step} response")
                else:
                    updated_params[key] = value
            except ValueError:
                updated_params[key] = value
        elif isinstance(value, dict):
            updated_params[key] = replace_references_in_parameters(value, step_number, previous_responses, tool_name)
        elif isinstance(value, list):
            updated_params[key] = [
                replace_references_in_parameters(item, step_number, previous_responses, tool_name) if isinstance(item, dict) else item
                for item in value
            ]
        else:
            updated_params[key] = value
    
    return updated_params


def build_parameter_generation_prompt(
    step_number: int,
    total_steps: int,
    tool_name: str,
    tool_graph: Dict[str, Any],
    table_schemas: Dict[str, Any],
    tool_specifications: List[Dict[str, Any]],
    previous_responses: List[Dict[str, Any]]
) -> str:
    """Build a prompt for generating parameters for a single tool in a workflow sequence."""
    
    # Get tool spec for this specific tool
    tool_specs_dict = {spec["name"]: spec for spec in tool_specifications}
    tool_spec = tool_specs_dict.get(tool_name, {})
    
    # Get tool data from graph
    tool_data = tool_graph.get(tool_name, {})
    output_table = tool_data.get("output", "")
    req_refs = tool_data.get("mandatory_reference_inputs", [])
    opt_refs = tool_data.get("optional_reference_inputs", [])
    
    # Build context from previous actions and responses
    context_str = ""
    if previous_responses:
        context_str = "\n## Previous Tool Calls and Responses:\n"
        for i, prev_response in enumerate(previous_responses, 1):
            tool_name_prev = prev_response.get("tool_name", "")
            params_prev = prev_response.get("parameters", {})
            response_prev = prev_response.get("response", "")
            
            # Try to parse response as JSON for better readability
            try:
                response_obj = json.loads(response_prev)
                response_formatted = json.dumps(response_obj, indent=2)
            except (json.JSONDecodeError, TypeError):
                response_formatted = response_prev
            
            # Truncate long responses
            response_preview = response_formatted[:2000] + "\n... (truncated)" if len(response_formatted) > 2000 else response_formatted
            
            context_str += f"\n### Step {i}: {tool_name_prev}\n"
            context_str += f"Parameters: {json.dumps(params_prev, indent=2)}\n"
            context_str += f"Response: {response_preview}\n"
    
    # Format table schemas (truncate if too long)
    schemas_str = json.dumps(table_schemas, indent=2)
    if len(schemas_str) > 10000:
        schemas_str = schemas_str[:10000] + "\n... (truncated)"
    
    # Format tool specification
    tools_str = json.dumps(tool_spec, indent=2)
    
    # Add special constraints for order_catalog_item
    catalog_item_constraint = ""
    if tool_name == "order_catalog_item":
        valid_catalog_items = get_valid_catalog_item_sys_ids()
        catalog_items_list = "\n".join([f"  - {sys_id}: {name}" for sys_id, name in valid_catalog_items.items()])
        catalog_item_constraint = f"""

## IMPORTANT CONSTRAINT FOR order_catalog_item:
You MUST use one of the following valid catalog item sys_ids for the 'item' parameter:
{catalog_items_list}

DO NOT use any other catalog item sys_id. Only these sys_ids are valid for ordering catalog items.
"""
    
    prompt = f"""You are generating realistic parameters for step {step_number} of {total_steps} in a ServiceNow workflow sequence.

Current tool: {tool_name}

Tool outputs to table: {output_table}
Mandatory reference inputs: {req_refs}
Optional reference inputs: {opt_refs}

{context_str}

## Table Schemas:
{schemas_str}

## Tool Specification:
{tools_str}
{catalog_item_constraint}
## Instructions:
Generate parameters for the tool "{tool_name}" at step {step_number}. 
1. Include all mandatory parameters
2. Include optional parameters that make sense contextually
3. For reference inputs that require data from previous steps, use the actual IDs/values from the previous responses shown above
4. Extract relevant IDs (sys_id, number, etc.) from previous responses and use them directly
5. Use realistic, contextually appropriate parameter values based on the table schemas
6. Make sure the parameters are consistent with the workflow context
7. {f"CRITICAL: For order_catalog_item, you MUST use one of the valid catalog item sys_ids listed above. Do not use any other sys_id." if tool_name == "order_catalog_item" else ""}

## Output Format:
Return a SINGLE tool call object in JSON format:
{{
  "tool_name": "{tool_name}",
  "parameters": {{
    "param1": "value1",
    "param2": "value2"
  }}
}}

Generate parameters for step {step_number}. Output ONLY the JSON object without any markdown code blocks or additional text."""
    
    return prompt


async def generate_single_tool_parameters(
    client: openai.AsyncOpenAI,
    model: str,
    step_number: int,
    total_steps: int,
    tool_name: str,
    tool_graph: Dict[str, Any],
    table_schemas: Dict[str, Any],
    tool_specifications: List[Dict[str, Any]],
    previous_responses: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Generate parameters for a single tool in a workflow sequence using LLM."""
    
    prompt = build_parameter_generation_prompt(
        step_number, total_steps, tool_name, tool_graph, 
        table_schemas, tool_specifications, previous_responses
    )
    
    response = await client.chat.completions.create(
        model=model,
        messages=[
            {"role": "user", "content": prompt}
        ],
        temperature=1,
    )
    
    result_text = response.choices[0].message.content.strip()
    
    # Parse JSON from response (handle markdown code blocks if present)
    json_match = re.search(r'\{.*\}', result_text, re.DOTALL)
    if json_match:
        json_str = json_match.group()
    else:
        json_str = result_text
    
    # Remove markdown code block markers if present
    json_str = json_str.replace('```json', '').replace('```', '').strip()
    
    try:
        tool_call = json.loads(json_str)
        if not isinstance(tool_call, dict) or "tool_name" not in tool_call:
            raise ValueError("Response is not a valid tool call object")
        
        # Ensure tool name matches
        if tool_call.get("tool_name") != tool_name:
            print(f"Warning: Tool name mismatch at step {step_number}: expected {tool_name}, got {tool_call.get('tool_name')}")
            tool_call["tool_name"] = tool_name
        
        return tool_call
    except json.JSONDecodeError as e:
        print(f"Error parsing JSON response: {e}")
        print(f"Response text: {result_text[:500]}...")
        raise


async def generate_and_execute_workflow(
    client: openai.AsyncOpenAI,
    model: str,
    mcp_server: ServiceNowMCP,
    workflow_tools: List[str],
    tool_graph: Dict[str, Any],
    table_schemas: Dict[str, Any],
    tool_specifications: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Generate parameters and execute tools iteratively, using responses for subsequent steps."""
    
    workflow_calls = []
    previous_responses = []
    
    for step_number, tool_name in enumerate(workflow_tools, 1):
        print(f"\n  Step {step_number}/{len(workflow_tools)}: Generating parameters for {tool_name}...")
        
        try:
            # Generate parameters for this tool
            tool_call = await generate_single_tool_parameters(
                client, model, step_number, len(workflow_tools), tool_name,
                tool_graph, table_schemas, tool_specifications, previous_responses
            )
            
            parameters = tool_call.get("parameters", {})
            
            # Replace any REF_TO_STEP_X placeholders with actual IDs from previous responses
            # Also validate catalog item sys_ids for order_catalog_item
            parameters = replace_references_in_parameters(parameters, step_number, previous_responses, tool_name)
            
            print(f"  Step {step_number}/{len(workflow_tools)}: Executing {tool_name}...")
            
            # Execute the tool call
            try:
                response_text = await execute_tool_call(mcp_server, tool_name, parameters)
                print(f"  ✅ Step {step_number}/{len(workflow_tools)}: {tool_name} executed successfully")
            except Exception as e:
                print(f"  ⚠️ Step {step_number}/{len(workflow_tools)}: {tool_name} execution failed: {e}")
                response_text = json.dumps({"error": str(e)})
            
            # Store the tool call with response
            tool_call_with_response = {
                "tool_name": tool_name,
                "parameters": parameters,
                "response": response_text
            }
            workflow_calls.append(tool_call_with_response)
            previous_responses.append(tool_call_with_response)
            
            # Small delay between actions
            await asyncio.sleep(0.5)
            
        except Exception as e:
            print(f"  ❌ Error at step {step_number}: {e}")
            import traceback
            traceback.print_exc()
            # Continue with next step or break
            break
    
    return workflow_calls


async def generate_workflows_with_parameters(
    num_workflows: int,
    model_name: str,
    opt_prob: float = 0.1,
    max_calls_per_tool: int = 2,
    seed: Optional[int] = None
) -> List[List[Dict[str, Any]]]:
    """Generate multiple workflows with LLM-generated parameters."""
    
    # Initialize OpenRouter client
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise ValueError("OPENROUTER_API_KEY environment variable not set")
    
    client = openai.AsyncOpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=api_key
    )
    
    # Get paths relative to this script
    script_dir = Path(__file__).parent
    
    # Paths to required files
    tool_graph_path = script_dir.parent / "tools" / "artifacts" / "tool_graph.json"
    schemas_path = script_dir.parent / "prompts" / "compressed_schemas.json"
    unique_tables_path = script_dir.parent / "prompts" / "all_unique_tables.json"
    tool_specs_path = script_dir.parent / "prompts" / "compressed_tool_specs.json"
    
    # Check if files exist
    if not tool_graph_path.exists():
        raise FileNotFoundError(f"Tool graph file not found: {tool_graph_path}")
    if not schemas_path.exists():
        raise FileNotFoundError(f"Table schemas file not found: {schemas_path}")
    if not unique_tables_path.exists():
        raise FileNotFoundError(f"Unique tables file not found: {unique_tables_path}")
    if not tool_specs_path.exists():
        raise FileNotFoundError(f"Tool specifications file not found: {tool_specs_path}")
    
    # Load data
    print("Loading tool graph...")
    tool_graph = load_tool_graph(tool_graph_path)
    print(f"✅ Loaded {len(tool_graph)} tools")
    
    print("Loading table schemas...")
    table_schemas = load_table_schemas(schemas_path, unique_tables_path)
    print(f"✅ Loaded schemas for {len(table_schemas)} tables")
    
    print("Loading tool specifications...")
    tool_specifications = load_tool_specifications(tool_specs_path)
    print(f"✅ Loaded {len(tool_specifications)} tool specifications")
    
    # Initialize MCP server
    print("\nInitializing MCP server...")
    mcp_server = await initialize_mcp_server()
    
    workflows = []
    for i in range(num_workflows):
        print(f"\n{'='*60}")
        print(f"Generating workflow {i+1}/{num_workflows}...")
        print(f"{'='*60}")
        
        try:
            # Generate workflow structure
            workflow_tools = sample_workflow_from_graph(
                tool_graph_path=tool_graph_path,
                opt_prob=opt_prob,
                max_calls_per_tool=max_calls_per_tool,
                seed=seed + i if seed is not None else None
            )
            
            print(f"Generated workflow structure with {len(workflow_tools)} tools:")
            for j, tool_name in enumerate(workflow_tools, 1):
                print(f"  {j}. {tool_name}")
            
            # Generate parameters and execute tools iteratively
            print(f"\nGenerating parameters and executing tools using {model_name}...")
            workflow_with_params = await generate_and_execute_workflow(
                client, model_name, mcp_server, workflow_tools, 
                tool_graph, table_schemas, tool_specifications
            )
            
            workflows.append(workflow_with_params)
            print(f"\n✅ Generated workflow {i+1} with {len(workflow_with_params)} tool calls")
            
        except Exception as e:
            print(f"❌ Error generating workflow {i+1}: {e}")
            import traceback
            traceback.print_exc()
            continue
    
    return workflows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Generate workflows from dependency graph with LLM-generated parameters"
    )
    parser.add_argument(
        "--num-workflows",
        type=int,
        default=1,
        help="Number of workflows to generate (default: 1)"
    )
    parser.add_argument(
        "--opt-prob",
        type=float,
        default=0.1,
        help="Probability of including each optional parameter (default: 0.1)"
    )
    parser.add_argument(
        "--max-calls-per-tool",
        type=int,
        default=2,
        help="Maximum number of times each tool can be called (default: 2)"
    )
    parser.add_argument(
        "--model",
        type=str,
        default="anthropic/claude-sonnet-4.5",
        help="LLM model name to use (default: claude-sonnet-4.5)"
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Random seed for reproducibility"
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default="dep_graph_workflows",
        help="Output directory for workflow JSON files (default: dep_graph_workflows)"
    )
    parser.add_argument(
        "--no-params",
        action="store_true",
        help="Skip LLM parameter generation, only generate workflow structure"
    )
    parser.add_argument(
        "--start-index",
        type=int,
        default=1,
        help="Starting index for output workflow filenames (default: 1)"
    )
    
    args = parser.parse_args()
    
    if args.no_params:
        # Just generate workflow structure without parameters
        print(f"Generating {args.num_workflows} workflow structure(s)...")
        for i in range(args.num_workflows):
            result = sample_workflow_from_graph(
                opt_prob=args.opt_prob,
                max_calls_per_tool=args.max_calls_per_tool,
                seed=args.seed + i if args.seed is not None else None
            )
            
            print(f"\nWorkflow {i+1} ({len(result)} tool calls):")
            for j, tool_name in enumerate(result, 1):
                print(f"  {j}. {tool_name}")
    else:
        # Generate workflows with LLM parameters
        print(f"Generating {args.num_workflows} workflow(s) with LLM-generated parameters...")
        workflows = asyncio.run(generate_workflows_with_parameters(
            num_workflows=args.num_workflows,
            model_name=args.model,
            opt_prob=args.opt_prob,
            max_calls_per_tool=args.max_calls_per_tool,
            seed=args.seed
        ))
        
        # Save workflows to files
        script_dir = Path(__file__).parent
        output_dir = script_dir / args.output_dir / args.model
        output_dir.mkdir(parents=True, exist_ok=True)
        
        for i, workflow in enumerate(workflows, start=args.start_index):
            filename = f"{i:04d}.json"
            file_path = output_dir / filename
            
            with open(file_path, "w") as f:
                json.dump(workflow, f, indent=2)
            
            print(f"💾 Saved workflow {i} to {file_path}")
        
        print(f"\n✅ All workflows saved to: {output_dir.absolute()}")

