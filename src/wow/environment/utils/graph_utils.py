import ast
import os
import json
from typing import Dict, Optional, Tuple
import requests
import matplotlib.pyplot as plt
import networkx as nx


def find_class_in_tree(tree: ast.AST, class_name: str) -> Optional[ast.ClassDef]:
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef) and n.name == class_name:
            return n
    return None


def extract_pydantic_fields_from_class(class_tree: ast.ClassDef) -> list[str]:
    """Parse a Pydantic BaseModel class definition and return a list of field names."""
    field_names = []
    for stmt in class_tree.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            field_names.append(stmt.target.id)
        elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target = stmt.targets[0]
            if isinstance(target, ast.Name):
                field_names.append(target.id)
    return field_names


def resolve_url_variable(var_name: str, func_node: ast.FunctionDef) -> Optional[str]:
    """Find the string value assigned to a variable in the function."""
    for node in ast.walk(func_node):
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id == var_name:
                    if isinstance(node.value, ast.JoinedStr):
                        # Handle f-strings like f"{config.api_url}/table/incident"
                        parts = []
                        for val in node.value.values:
                            if isinstance(val, ast.Constant):
                                parts.append(val.value)
                            else:
                                parts.append("{placeholder}")
                        return "".join(parts)
                    elif isinstance(node.value, ast.Constant):
                        return node.value.value
    return None


def extract_table_name(url: str, method: str) -> Optional[str]:
    """Extract table name from URL based on HTTP method."""
    if not url:
        return None

    parts = url.split("/")
    parts = [p for p in parts if p]

    if method == "post":
        # For POST: /table/incident -> "incident"
        return parts[-1] if parts and parts[-1] != "{placeholder}" else None
    elif method in ["put", "patch"]:
        # For PUT/PATCH: /table/incident/{id} -> "incident"
        # Last part is usually the ID (placeholder), so take second-to-last
        if len(parts) >= 2:
            if parts[-1] == "{placeholder}" and parts[-2] != "{placeholder}":
                return parts[-2]
            elif parts[-1] != "{placeholder}":
                return parts[-1]

    return None


def extract_source_field(node: ast.AST) -> Optional[str]:
    """Extract the source field from a value node (e.g., params.short_description)."""
    if isinstance(node, ast.Attribute):
        if isinstance(node.value, ast.Name) and node.value.id == "params":
            return f"params.{node.attr}"
    elif isinstance(node, ast.Constant):
        return f"constant:{node.value}"
    return None


def extract_payload_mapping(func_node: ast.FunctionDef) -> Dict[str, str]:
    """
    Extract mapping of payload fields to Pydantic input fields.
    Returns dict like: {"short_description": "params.short_description"}

    Handles both direct assignments and intermediate transformations:
    - data["field"] = params.field
    - user_id = resolve_user_id(..., params.assigned_to)
      data["assigned_to"] = user_id
    """
    mapping = {}
    # Track intermediate variables that come from params
    # var_name -> params.field_name
    intermediate_vars = {}

    for node in ast.walk(func_node):
        # Track intermediate variable assignments from function calls
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                var_name = node.targets[0].id

                # Check if the value is a function call with params.field as argument
                if isinstance(node.value, ast.Call):
                    for arg in node.value.args:
                        if isinstance(arg, ast.Attribute):
                            if isinstance(arg.value, ast.Name) and arg.value.id == "params":
                                # Found: var_name = some_func(..., params.field_name, ...)
                                intermediate_vars[var_name] = f"params.{arg.attr}"
                                break

        # Look for data dictionary assignments
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id == "data" and isinstance(node.value, ast.Dict):
                    # Initial data = {...} assignment
                    for key, value in zip(node.value.keys, node.value.values):
                        if isinstance(key, ast.Constant):
                            field_name = key.value
                            source = extract_source_field(value)
                            if source:
                                mapping[field_name] = source

        # Look for data["field"] = value or data[field] = value assignments
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Subscript):
                subscript = node.targets[0]
                if isinstance(subscript.value, ast.Name) and subscript.value.id == "data":
                    if isinstance(subscript.slice, ast.Constant):
                        field_name = subscript.slice.value

                        # Check if value is a direct params.field reference
                        source = extract_source_field(node.value)
                        if source:
                            mapping[field_name] = source
                        # Check if value is an intermediate variable from params
                        elif isinstance(node.value, ast.Name):
                            var_name = node.value.id
                            if var_name in intermediate_vars:
                                mapping[field_name] = intermediate_vars[var_name]

    return mapping


def extract_url_id_field(func_node: ast.FunctionDef, operation_type: str) -> Optional[str]:
    """
    Extract the Pydantic field name used as the ID in DELETE/PUT/PATCH operations.

    These operations use an ID in the URL to identify which record to delete/update:
    - DELETE: url = f"{config.api_url}/table/incident/{incident_id}"
    - PUT/PATCH: url = f"{config.api_url}/table/asset/{asset_sys_id}"

    Handles both direct and intermediate variable patterns:
    - Direct: api_url = f"{config.api_url}/table/alm_asset/{params.asset_id}"
    - Intermediate: asset_sys_id = resolve_asset_id(..., params.asset_id)
                   api_url = f"{config.api_url}/table/alm_asset/{asset_sys_id}"
    - Keyword args: get_params = GetScriptIncludeParams(script_include_id=params.script_include_id)
                   get_result = get_script_include(..., get_params)
                   sys_id = get_result["script_include"]["sys_id"]
                   api_url = f".../{sys_id}"

    Args:
        func_node: The function AST node to analyze
        operation_type: The HTTP method ("delete", "put", or "patch")

    Returns:
        The pydantic field name (e.g., "asset_id") or None if not found.
    """
    # Track intermediate variables that come from params
    # Maps: var_name -> pydantic_field_name
    intermediate_vars = {}

    # First pass: track intermediate variable assignments
    for node in ast.walk(func_node):
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                var_name = node.targets[0].id

                # Check if value is direct attribute access from params
                # e.g., incident_id = params.incident_id
                if isinstance(node.value, ast.Attribute):
                    if isinstance(node.value.value, ast.Name) and node.value.value.id == "params":
                        # Found: var_name = params.field_name
                        intermediate_vars[var_name] = node.value.attr

                # Check if value is a function call with params.field as argument
                elif isinstance(node.value, ast.Call):
                    # Check positional arguments
                    for arg in node.value.args:
                        if isinstance(arg, ast.Attribute):
                            if isinstance(arg.value, ast.Name) and arg.value.id == "params":
                                # Found: var_name = some_func(..., params.field_name, ...)
                                intermediate_vars[var_name] = arg.attr
                                break
                        # Also check if positional arg is an intermediate variable
                        elif isinstance(arg, ast.Name):
                            if arg.id in intermediate_vars:
                                # Propagate: var_name = func(..., intermediate_var)
                                intermediate_vars[var_name] = intermediate_vars[arg.id]
                                break

                    # Check keyword arguments
                    for keyword in node.value.keywords:
                        if isinstance(keyword.value, ast.Attribute):
                            if isinstance(keyword.value.value, ast.Name) and keyword.value.value.id == "params":
                                # Found: var_name = SomeClass(key=params.field_name)
                                intermediate_vars[var_name] = keyword.value.attr
                                break
                        # Also check if keyword value is an intermediate variable
                        elif isinstance(keyword.value, ast.Name):
                            if keyword.value.id in intermediate_vars:
                                # Propagate: var_name = func(..., intermediate_var)
                                intermediate_vars[var_name] = intermediate_vars[keyword.value.id]
                                break

                # Check if value is a subscript of an intermediate variable
                # e.g., script_include = get_result["script_include"]
                elif isinstance(node.value, ast.Subscript):
                    if isinstance(node.value.value, ast.Name):
                        parent_var = node.value.value.id
                        if parent_var in intermediate_vars:
                            # Propagate the tracking through subscript access
                            intermediate_vars[var_name] = intermediate_vars[parent_var]

    # Second pass: find the DELETE/PUT/PATCH request and extract ID from URL
    for stmt in ast.walk(func_node):
        if isinstance(stmt, ast.Call):
            if isinstance(stmt.func, ast.Attribute) and isinstance(stmt.func.value, ast.Name):
                if stmt.func.value.id == "requests" and stmt.func.attr.lower() == operation_type:
                    # Found the request, get the URL
                    if stmt.args:
                        url_node = stmt.args[0]

                        # Check if URL is a variable
                        if isinstance(url_node, ast.Name):
                            url_var = url_node.id

                            # Find the URL variable assignment
                            for url_stmt in ast.walk(func_node):
                                if isinstance(url_stmt, ast.Assign):
                                    if len(url_stmt.targets) == 1 and isinstance(url_stmt.targets[0], ast.Name):
                                        if url_stmt.targets[0].id == url_var:
                                            # Found URL assignment, check if it's an f-string
                                            if isinstance(url_stmt.value, ast.JoinedStr):
                                                # Get the last formatted value (the ID at the end of URL)
                                                for val in reversed(url_stmt.value.values):
                                                    if isinstance(val, ast.FormattedValue):
                                                        # Check if it's a direct params.xyz
                                                        if isinstance(val.value, ast.Attribute):
                                                            if isinstance(val.value.value, ast.Name) and val.value.value.id == "params":
                                                                return val.value.attr
                                                        # Check if it's an intermediate variable
                                                        elif isinstance(val.value, ast.Name):
                                                            var_name = val.value.id
                                                            if var_name in intermediate_vars:
                                                                return intermediate_vars[var_name]
                                                        # Found a formatted value, stop looking
                                                        break
                        break

    return None


def is_optional_field(field_node: ast.AnnAssign) -> bool:
    """Check if a Pydantic field is marked as Optional."""
    if not field_node.annotation:
        return False

    annotation = field_node.annotation

    # Check for Optional[Type] pattern
    if isinstance(annotation, ast.Subscript):
        if isinstance(annotation.value, ast.Name) and annotation.value.id == "Optional":
            return True

    return False


def extract_pydantic_field_info(class_tree: ast.ClassDef) -> Dict[str, Dict]:
    """
    Parse a Pydantic BaseModel class and return detailed field info.
    Returns dict like: {"field_name": {"optional": True/False}}
    """
    fields_info = {}

    for stmt in class_tree.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            field_name = stmt.target.id
            is_optional = is_optional_field(stmt)
            fields_info[field_name] = {"optional": is_optional}

    return fields_info


def check_if_reference_field(table_name: str, field_name: str, instance_url: str, auth: Tuple[str, str]) -> Optional[str]:
    """
    Check if a field in a ServiceNow table is a reference field.
    Returns the referenced table name if it's a reference, None otherwise.
    """
    # Skip fields with dots in them (nested references like "cost.currency")
    if "." in field_name:
        return None

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    url = f"{instance_url}/api/1855230/field_ref_checker/check"
    data = {
        "table_name": table_name,
        "field_name": field_name
    }

    try:
        response = requests.post(url, headers=headers, json=data, auth=auth)

        # Don't raise on 500 errors - the API might return 500 for non-existent fields
        if response.status_code == 500:
            print(f"  -> Field {field_name} not found or error in table {table_name} (500 error)")
            return None

        response.raise_for_status()
        result = response.json()

        # Extract reference_table from response
        if result.get("result"):
            ref_table = result["result"].get("reference_table", "")
            # Return the referenced table if it's not empty
            return ref_table if ref_table else None

        return None
    except requests.exceptions.HTTPError as e:
        if e.response.status_code != 500:
            print(f"  -> HTTP error checking {table_name}.{field_name}: {e}")
        return None
    except Exception as e:
        print(f"  -> Error checking reference for {table_name}.{field_name}: {e}")
        return None


def get_servicenow_credentials() -> Tuple[str, Tuple[str, str]]:
    """Get ServiceNow credentials from environment variables."""
    instance_url = os.getenv("SNOW_INSTANCE_URL")
    username = os.getenv("SNOW_INSTANCE_UNAME")
    password = os.getenv("SNOW_INSTANCE_PWD")

    if not all([instance_url, username, password]):
        raise ValueError("Missing ServiceNow credentials in environment variables")

    return instance_url, (username, password)


def determine_main_operation(func_node: ast.FunctionDef) -> Optional[str]:
    """
    Determine the main operation type (post/put/patch/delete) from a function.
    Returns the method in lowercase or None if not found.
    """
    operation_priority = {"delete": 4, "post": 3, "put": 2, "patch": 1}
    found_operations = []

    for stmt in ast.walk(func_node):
        if isinstance(stmt, ast.Call):
            if isinstance(stmt.func, ast.Attribute) and isinstance(stmt.func.value, ast.Name):
                if stmt.func.value.id == "requests":
                    method = stmt.func.attr.lower()
                    if method in operation_priority:
                        found_operations.append(method)

    # Return the operation with highest priority
    if found_operations:
        return max(found_operations, key=lambda x: operation_priority[x])

    return None


def get_target_table_from_url(url: str) -> Optional[str]:
    """Extract the target table name from a URL."""
    if not url:
        return None

    parts = url.split("/")
    parts = [p for p in parts if p and p != "{placeholder}"]

    # Look for 'table/' pattern and get the next part
    for i, part in enumerate(parts):
        if part == "table" and i + 1 < len(parts):
            return parts[i + 1]

    return None


def extract_get_query_references(func_node: ast.FunctionDef, instance_url: str, auth: Tuple[str, str]) -> list[tuple[str, str]]:
    """
    Extract reference relationships from GET request patterns.

    Detects when a param field is used in a GET request to query a table,
    then checks if the queried field is itself a reference to determine the actual reference.

    Example pattern:
       query_params = {"sysparm_query": f"u_group={params.group_id}"}
       requests.get(f"{config.api_url}/table/u_user_group_clearance", params=query_params)

       Steps:
       1. Identifies queried table: u_user_group_clearance
       2. Extracts field being filtered: u_group
       3. Extracts param being used: params.group_id
       4. Checks if u_group in u_user_group_clearance is a reference field
       5. If it references sys_user_group, returns: ("group_id", "sys_user_group")

    Returns:
        List of tuples: (pydantic_field, referenced_table)
    """
    references = []
    intermediate_vars = {}

    for node in ast.walk(func_node):
        # Track intermediate variable assignments from params
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                var_name = node.targets[0].id
                if isinstance(node.value, ast.Attribute):
                    if isinstance(node.value.value, ast.Name) and node.value.value.id == "params":
                        intermediate_vars[var_name] = node.value.attr

        # Look for requests.get() calls
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                if node.func.value.id == "requests" and node.func.attr == "get":
                    if not node.args:
                        continue

                    url_node = node.args[0]
                    queried_table = None

                    # Extract table from URL
                    if isinstance(url_node, ast.Name):
                        url_var = url_node.id
                        for stmt in ast.walk(func_node):
                            if isinstance(stmt, ast.Assign):
                                if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                                    if stmt.targets[0].id == url_var:
                                        if isinstance(stmt.value, ast.JoinedStr):
                                            url_parts = []
                                            for val in stmt.value.values:
                                                if isinstance(val, ast.Constant):
                                                    url_parts.append(val.value)
                                            url_str = "".join(url_parts)
                                            queried_table = get_target_table_from_url(url_str)
                                            break
                    elif isinstance(url_node, ast.JoinedStr):
                        url_parts = []
                        for val in url_node.values:
                            if isinstance(val, ast.Constant):
                                url_parts.append(val.value)
                        url_str = "".join(url_parts)
                        queried_table = get_target_table_from_url(url_str)

                    if not queried_table:
                        continue

                    # Find the params keyword argument
                    query_params_node = None
                    for keyword in node.keywords:
                        if keyword.arg == "params":
                            query_params_node = keyword.value
                            break

                    if not query_params_node:
                        continue

                    # If params is a variable, find its assignment
                    if isinstance(query_params_node, ast.Name):
                        query_params_var = query_params_node.id
                        for stmt in ast.walk(func_node):
                            if isinstance(stmt, ast.Assign):
                                if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                                    if stmt.targets[0].id == query_params_var:
                                        if isinstance(stmt.value, ast.Dict):
                                            query_params_node = stmt.value
                                            break

                    # Parse the query_params dict to find sysparm_query
                    if isinstance(query_params_node, ast.Dict):
                        for key, value in zip(query_params_node.keys, query_params_node.values):
                            if isinstance(key, ast.Constant) and key.value == "sysparm_query":
                                if isinstance(value, ast.JoinedStr):
                                    queried_field = None
                                    pydantic_field = None

                                    for val in value.values:
                                        # Extract field name before '='
                                        if isinstance(val, ast.Constant) and '=' in str(val.value):
                                            const_str = str(val.value)
                                            if '=' in const_str:
                                                queried_field = const_str.split('=')[0].strip()

                                        # Extract the formatted value (params.field or variable)
                                        if isinstance(val, ast.FormattedValue):
                                            if isinstance(val.value, ast.Attribute):
                                                if isinstance(val.value.value, ast.Name) and val.value.value.id == "params":
                                                    pydantic_field = val.value.attr
                                            elif isinstance(val.value, ast.Name):
                                                var_name = val.value.id
                                                if var_name in intermediate_vars:
                                                    pydantic_field = intermediate_vars[var_name]

                                    # Check if the queried field is a reference field
                                    if queried_field and pydantic_field:
                                        ref_table = check_if_reference_field(queried_table, queried_field, instance_url, auth)
                                        if ref_table:
                                            references.append((pydantic_field, ref_table))

    return references


def create_dependency_graph(json_file_path: str) -> nx.DiGraph:
    """
    Create a dependency graph from the tool_graph.json file.

    Each tool is a node. An edge exists from toolA to toolB if toolA's output
    matches any table name in toolB's reference inputs.

    Args:
        json_file_path: Path to the tool_graph.json file

    Returns:
        A NetworkX directed graph with tools as nodes and dependencies as edges.
    """
    # Load the tool graph JSON
    with open(json_file_path, 'r') as f:
        tool_graph = json.load(f)

    # Create a directed graph
    G = nx.DiGraph()

    # Add all tools as nodes with their tool_type as an attribute
    for tool_name, tool_data in tool_graph.items():
        G.add_node(tool_name, tool_type=tool_data.get("tool_type", "unknown"))

    # Add edges based on dependencies
    for tool_name, tool_data in tool_graph.items():
        output_table = tool_data.get("output", "")

        # Skip if no output (e.g., delete operations)
        if not output_table:
            continue

        # Check all other tools to see if they reference this output
        for other_tool_name, other_tool_data in tool_graph.items():
            # Get all reference inputs
            mandatory_refs = other_tool_data.get("mandatory_reference_inputs", [])
            optional_refs = other_tool_data.get("optional_reference_inputs", [])
            all_refs = mandatory_refs + optional_refs

            # Extract table names from references (format: "table_name.attribute_name")
            referenced_tables = set()
            for ref in all_refs:
                if "." in ref:
                    table_name = ref.split(".")[0]
                    referenced_tables.add(table_name)

            # If current tool's output matches any referenced table, add edge
            if output_table in referenced_tables:
                G.add_edge(tool_name, other_tool_name)

    return G


def visualize_tool_graph(G: nx.DiGraph, output_path: str) -> None:
    """
    Visualize a tool dependency graph and save it as an image.

    Args:
        G: A NetworkX directed graph with tools as nodes
        output_path: Path where the visualization should be saved
    """

    # Create visualization with better styling
    _, ax = plt.subplots(figsize=(40, 20), facecolor='white')

    # Define colors for different tool types
    color_map = {
        'post': '#4CAF50',    # Green for CREATE operations
        'put': '#2196F3',     # Blue for UPDATE operations
        'patch': '#FF9800',   # Orange for PATCH operations
        'delete': '#F44336',  # Red for DELETE operations
        'unknown': '#9E9E9E'  # Gray for unknown
    }

    # Group nodes by tool_type for clustered layout
    tool_types_order = ['post', 'put', 'patch', 'delete']
    nodes_by_type = {t: [] for t in tool_types_order}

    for node in G.nodes():
        tool_type = G.nodes[node].get('tool_type', 'unknown')
        if tool_type in nodes_by_type:
            nodes_by_type[tool_type].append(node)

    # Create grid layout - each operation type gets a rectangular region
    pos = {}

    # Define grid parameters
    nodes_per_row = 4  # Number of nodes per row in each grid
    x_spacing = 3.0    # Horizontal spacing between nodes
    y_spacing = 2.5    # Vertical spacing between nodes
    region_x_offset = 14  # Horizontal spacing between operation type regions

    # Starting x position for each operation type region
    region_x_starts = [0, region_x_offset, region_x_offset * 2, region_x_offset * 3]

    for col_idx, tool_type in enumerate(tool_types_order):
        nodes = sorted(nodes_by_type[tool_type])
        num_nodes = len(nodes)

        if num_nodes == 0:
            continue

        # Calculate grid dimensions for this operation type
        num_rows = (num_nodes + nodes_per_row - 1) // nodes_per_row  # Ceiling division

        # Calculate center offset to center the grid
        grid_width = min(nodes_per_row, num_nodes) * x_spacing
        grid_height = num_rows * y_spacing

        # Center the grid vertically
        y_offset = -grid_height / 2 + y_spacing / 2

        for idx, node in enumerate(nodes):
            row = idx // nodes_per_row
            col = idx % nodes_per_row

            x = region_x_starts[col_idx] + col * x_spacing
            y = y_offset + row * y_spacing

            pos[node] = (x, y)

    # Get node colors based on tool_type
    node_colors = [color_map.get(G.nodes[node].get('tool_type', 'unknown'), '#9E9E9E')
                   for node in G.nodes()]

    # Draw edges with bolder color and arrows stopping at node boundary
    nx.draw_networkx_edges(
        G, pos,
        edge_color='#555555',
        arrows=True,
        arrowsize=18,
        arrowstyle='-|>',
        connectionstyle='arc3,rad=0.15',
        alpha=0.6,
        width=2.0,
        min_source_margin=32,
        min_target_margin=32,
        ax=ax
    )

    # Draw nodes with border
    nx.draw_networkx_nodes(
        G, pos,
        node_color=node_colors,
        node_size=3500,
        alpha=0.95,
        edgecolors='#333333',
        linewidths=2.5,
        ax=ax
    )

    # Draw labels with better formatting
    labels = {node: node.replace('_', '\n') for node in G.nodes()}
    nx.draw_networkx_labels(
        G, pos,
        labels=labels,
        font_size=6,
        font_weight='bold',
        font_family='sans-serif',
        font_color='white',
        ax=ax
    )

    # Add column headers for each operation type
    column_headers = [
        ('CREATE (POST)', color_map['post']),
        ('UPDATE (PUT)', color_map['put']),
        ('MODIFY (PATCH)', color_map['patch']),
        ('DELETE', color_map['delete'])
    ]

    # Calculate y position for headers (above the topmost nodes)
    y_max = max(y for x, y in pos.values()) if pos else 0
    header_y = y_max + 2.5

    # Position headers at the center of each region
    for region_idx, (header_text, color) in enumerate(column_headers):
        # Calculate center x position for this region
        region_nodes = nodes_by_type[tool_types_order[region_idx]]
        if not region_nodes:
            continue

        # Center of the region grid
        num_cols_in_region = min(nodes_per_row, len(region_nodes))
        region_center_x = region_x_starts[region_idx] + (num_cols_in_region - 1) * x_spacing / 2

        ax.text(
            region_center_x, header_y,
            header_text,
            fontsize=14,
            fontweight='bold',
            ha='center',
            va='center',
            color='white',
            bbox=dict(
                boxstyle='round,pad=0.6',
                facecolor=color,
                edgecolor='#333333',
                linewidth=2.5,
                alpha=0.95
            )
        )

    # Add title
    ax.set_title(
        "Tool Dependency Graph",
        fontsize=24,
        fontweight='bold',
        pad=30,
        color='#333333'
    )


    # Add stats annotation
    stats_text = f"Total Tools: {len(G.nodes())}\nTotal Dependencies: {len(G.edges())}"
    ax.text(
        0.99, 0.01,
        stats_text,
        transform=ax.transAxes,
        fontsize=11,
        verticalalignment='bottom',
        horizontalalignment='right',
        bbox=dict(boxstyle='round', facecolor='white', alpha=0.9, edgecolor='#333333'),
        family='monospace'
    )

    ax.axis('off')
    plt.tight_layout()

    # Save the graph with high quality
    plt.savefig(output_path, dpi=300, bbox_inches='tight', facecolor='white')
    print(f"Graph visualization saved to {output_path}")
    print(f"  Total nodes: {len(G.nodes())}")
    print(f"  Total edges: {len(G.edges())}")

    plt.close()
