import ast
import json
from pathlib import Path
from typing import Dict, Optional, Set
from tqdm import tqdm

from wow.environment.utils.graph_utils import (
    find_class_in_tree,
    extract_pydantic_field_info,
    resolve_url_variable,
    extract_payload_mapping,
    extract_url_id_field,
    check_if_reference_field,
    get_servicenow_credentials,
    determine_main_operation,
    get_target_table_from_url,
    create_dependency_graph,
    visualize_tool_graph,
    extract_get_query_references
)
from wow.environment.utils.interactive_graph import create_interactive_graph

SERVICE_NOW_MCP_PATH = Path(__file__).parent.parent.parent.parent.parent / "submodules" / "servicenow-mcp" / "src" / "servicenow_mcp" / "tools"
GRAPH_TABLES_FILE = Path(__file__).parent / "graph_tables.txt"

# Hardcoded tool metadata for tools that cannot be parsed using common patterns
HARDCODED_TOOL_METADATA = {
    "order_catalog_item": {
        "mandatory_reference_inputs": [
            "sc_cat_item.item_id",
            "sys_user.requested_for"
        ],
        "optional_reference_inputs": [],
        "output": "sc_request",
        "tool_type": "post"
    }
}


def load_allowed_tools() -> Set[str]:
    """Load the list of allowed tools from graph_tables.txt."""
    with open(GRAPH_TABLES_FILE, "r") as f:
        return {line.strip() for line in f if line.strip()}


def extract_tool_metadata(module_fname: str, tool_name: str, instance_url: str, auth: tuple) -> Optional[Dict]:
    """Extract metadata for a single tool function."""
    module_file = SERVICE_NOW_MCP_PATH / module_fname
    with open(module_file, "r") as file:
        tree = ast.parse(file.read())

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == tool_name:
            # Determine the main operation type
            tool_type = determine_main_operation(node)
            if not tool_type:
                return None

            # Initialize metadata structure
            metadata = {
                "mandatory_reference_inputs": [],
                "optional_reference_inputs": [],
                "output": "",
                "tool_type": tool_type
            }

            # Extract Pydantic field info from params argument
            pydantic_fields_info = {}
            pydantic_class_name = None

            for arg in node.args.args:
                if arg.arg == "params" and arg.annotation:
                    if isinstance(arg.annotation, ast.Name):
                        pydantic_class_name = arg.annotation.id
                        class_node = find_class_in_tree(tree, pydantic_class_name)
                        if class_node:
                            pydantic_fields_info = extract_pydantic_field_info(class_node)

            # Extract payload mapping (pydantic field -> payload field)
            payload_mapping = extract_payload_mapping(node)

            # Find the target table by looking for the main operation's URL
            target_table = None
            for stmt in ast.walk(node):
                if isinstance(stmt, ast.Call):
                    if isinstance(stmt.func, ast.Attribute) and isinstance(stmt.func.value, ast.Name):
                        if stmt.func.value.id == "requests":
                            method = stmt.func.attr.lower()
                            if method == tool_type and stmt.args:
                                url_node = stmt.args[0]
                                if isinstance(url_node, ast.Name):
                                    url_var = url_node.id
                                    url = resolve_url_variable(url_var, node)
                                    target_table = get_target_table_from_url(url)
                                    break

            if not target_table:
                return None

            # Set output based on tool_type
            if tool_type == "delete":
                metadata["output"] = ""
            else:
                metadata["output"] = target_table

            # For DELETE, PUT, and PATCH operations, extract the ID field used in the URL
            if tool_type in ["delete", "put", "patch"]:
                id_field = extract_url_id_field(node, tool_type)
                if id_field:
                    # The ID field references a record in the target table
                    reference_str = f"{target_table}.{id_field}"
                    metadata["mandatory_reference_inputs"].append(reference_str)

            # For POST, PUT, and PATCH operations, also check payload fields for references
            if tool_type in ["post", "put", "patch"]:
                # Create reverse mapping: payload_field -> pydantic_field
                payload_to_pydantic = {}
                for payload_field, source in payload_mapping.items():
                    if source.startswith("params."):
                        pydantic_field = source.replace("params.", "")
                        payload_to_pydantic[payload_field] = pydantic_field

                # Check each pydantic field that maps to a payload field
                for payload_field, pydantic_field in payload_to_pydantic.items():
                    if pydantic_field not in pydantic_fields_info:
                        continue

                    # Check if this payload field is a reference
                    ref_table = check_if_reference_field(target_table, payload_field, instance_url, auth)

                    if ref_table:
                        reference_str = f"{ref_table}.{pydantic_field}"
                        is_optional = pydantic_fields_info[pydantic_field]["optional"]

                        if is_optional:
                            metadata["optional_reference_inputs"].append(reference_str)
                        else:
                            metadata["mandatory_reference_inputs"].append(reference_str)

            # Extract GET query references for PUT and PATCH operations
            if tool_type in ["put", "patch"]:
                get_refs = extract_get_query_references(node, instance_url, auth)
                for pydantic_field, ref_table in get_refs:
                    reference_str = f"{ref_table}.{pydantic_field}"
                    # Add only if not already present
                    if reference_str not in metadata["mandatory_reference_inputs"]:
                        metadata["mandatory_reference_inputs"].append(reference_str)

            return metadata

    return None


def filter_tools_by_dependencies(tool_graph: Dict) -> Dict:
    """
    Remove tools whose mandatory reference inputs are not satisfied by outputs from other tools.
    This cascades - if a tool is removed, tools that depend on its output are also removed.
    """
    filtered_graph = tool_graph.copy()
    removed_count = 0

    while True:
        # Build set of available output tables
        available_outputs = set()
        for tool_name, metadata in filtered_graph.items():
            output = metadata.get("output", "")
            if output:
                available_outputs.add(output)

        # Find tools to remove
        tools_to_remove = []
        for tool_name, metadata in filtered_graph.items():
            mandatory_refs = metadata.get("mandatory_reference_inputs", [])
            # Extract table names from references (format: "table.field")
            required_tables = {ref.split(".")[0] for ref in mandatory_refs if "." in ref}

            # Check if all required tables are available
            missing_tables = required_tables - available_outputs
            if missing_tables:
                tools_to_remove.append((tool_name, missing_tables))

        # If no tools to remove, we're done
        if not tools_to_remove:
            break

        # Remove tools
        for tool_name, missing_tables in tools_to_remove:
            del filtered_graph[tool_name]
            removed_count += 1
            print(f"  Removed {tool_name} - missing required tables: {missing_tables}")

    print(f"\nTotal tools removed: {removed_count}")
    print(f"Remaining tools: {len(filtered_graph)}")

    return filtered_graph


def construct_tool_graph() -> Dict:
    """
    Build a graph of all tools with their table interactions and field mappings.
    Automatically filters out tools whose mandatory reference inputs are not satisfied.
    """
    # Get ServiceNow credentials
    instance_url, auth = get_servicenow_credentials()

    # Load allowed tools
    allowed_tools = load_allowed_tools()

    init_file = SERVICE_NOW_MCP_PATH / "__init__.py"
    with open(init_file, "r") as file:
        tree = ast.parse(file.read())

    tool_metadatas = {}

    for node in tqdm(ast.walk(tree), desc="Extracting tool metadata"):
        if isinstance(node, ast.ImportFrom):
            module_fname = node.module.split(".")[-1] + ".py"
            tool_names = [alias.name for alias in node.names]
            for tool_name in tool_names:
                # Only process tools in the allowed list
                if tool_name not in allowed_tools:
                    continue

                # Check if tool has hardcoded metadata
                if tool_name in HARDCODED_TOOL_METADATA:
                    tool_metadatas[tool_name] = HARDCODED_TOOL_METADATA[tool_name]
                    continue

                # print(f"Processing {tool_name}...")
                metadata = extract_tool_metadata(module_fname, tool_name, instance_url, auth)
                if metadata:
                    tool_metadatas[tool_name] = metadata

    # Filter tools by dependency satisfaction
    print("\nFiltering tools by dependency satisfaction...")
    tool_metadatas = filter_tools_by_dependencies(tool_metadatas)

    return tool_metadatas


if __name__ == "__main__":
    tool_graph = construct_tool_graph()

    # Save to JSON file
    output_file = Path(__file__).parent / "artifacts" / "tool_graph.json"
    with open(output_file, "w") as f:
        json.dump(tool_graph, f, indent=2)

    print(f"\nTool graph saved to {output_file}")
    print(f"Found {len(tool_graph)} tools")

    # Create visual graph
    print("\nCreating visual dependency graph...")
    dependency_graph = create_dependency_graph(str(output_file))

    # Visualize and save the graph
    visualization_output = Path(__file__).parent / "artifacts" / "tool_dependency_graph.png"
    visualize_tool_graph(dependency_graph, str(visualization_output))

    # Create interactive HTML graph
    print("\nCreating interactive HTML graph...")
    output_file = Path(__file__).parent / "artifacts" / "tool_graph.json"
    html_output = Path(__file__).parent / "artifacts" / "tool_dependency_graph.html"
    create_interactive_graph(str(output_file), str(html_output))