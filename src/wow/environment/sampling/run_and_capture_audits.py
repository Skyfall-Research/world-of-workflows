#!/usr/bin/env python3
"""
Run workflows and capture audit logs.

This script executes workflows step-by-step, capturing audit logs for each step.
"""

import json
import argparse
import sys
import os
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from dotenv import load_dotenv

# Add servicenow-mcp submodule to Python path
script_dir = Path(__file__).parent
project_root = script_dir.parent.parent.parent.parent
servicenow_mcp_src = project_root / "submodules" / "servicenow-mcp" / "src"
if str(servicenow_mcp_src) not in sys.path:
    sys.path.insert(0, str(servicenow_mcp_src))

# Add src to path for wow imports
src_path = project_root / "src"
if str(src_path) not in sys.path:
    sys.path.insert(0, str(src_path))

from servicenow_mcp.server import ServiceNowMCP
from servicenow_mcp.utils.config import ServerConfig, AuthConfig, AuthType, BasicAuthConfig
from wow.environment.states import get_sys_audit, setup_auditing


def sync_env_vars():
    """Ensure both SNOW_ and SERVICENOW_ env vars are set."""
    mapping = {
        "SNOW_INSTANCE_URL": "SERVICENOW_INSTANCE_URL",
        "SNOW_INSTANCE_UNAME": "SERVICENOW_USERNAME",
        "SNOW_INSTANCE_PWD": "SERVICENOW_PASSWORD",
    }
    
    for snow_var, servicenow_var in mapping.items():
        snow_val = os.getenv(snow_var)
        servicenow_val = os.getenv(servicenow_var)
        
        if snow_val and not servicenow_val:
            os.environ[servicenow_var] = snow_val
        elif servicenow_val and not snow_val:
            os.environ[snow_var] = servicenow_val


async def execute_tool(mcp: ServiceNowMCP, tool_name: str, parameters: dict):
    """Execute a tool using ServiceNowMCP."""
    # We need to access the internal handler or use the server's call_tool method
    # mcp.mcp_server.call_tool() returns the handler function
    # The handler expects (name, arguments)
    
    handler = mcp._call_tool_impl
    return await handler(tool_name, parameters)


async def process_workflow(file_path: Path, output_dir: Path, mcp: ServiceNowMCP):
    """Process a single workflow file."""
    print(f"Processing {file_path.name}...")
    
    with open(file_path, 'r') as f:
        workflow = json.load(f)
        
    new_workflow = []
    
    for step_idx, step in enumerate(workflow):
        tool_name = step.get("tool_name")
        parameters = step.get("parameters", {})
        
        print(f"  Step {step_idx + 1}: {tool_name}")
        
        # Capture start time (UTC)
        # Subtract a buffer to ensure we catch everything
        start_dt = datetime.now(timezone.utc) - timedelta(seconds=2)
        start_time_str = start_dt.strftime("%Y-%m-%d %H:%M:%S")
        
        # Execute tool
        try:
            result = await execute_tool(mcp, tool_name, parameters)
            # result is a CallToolResult object or list of Content objects
            # We need to serialize it to JSON-compatible format
            
            response_content = []
            if hasattr(result, 'content'):
                for content in result.content:
                    text = getattr(content, 'text', None)
                    if text is None and isinstance(content, dict):
                        text = content.get('text')
                        
                    if text:
                        response_content.append(text)
                    else:
                        response_content.append(str(content))
            else:
                response_content.append(str(result))
                
            response = "\n".join(response_content)
            
        except Exception as e:
            print(f"    Error executing tool: {e}")
            response = f"Error: {str(e)}"
            
        # Capture end time (UTC)
        # Add a buffer
        end_dt = datetime.now(timezone.utc) + timedelta(seconds=5)
        end_time_str = end_dt.strftime("%Y-%m-%d %H:%M:%S")
        
        # Fetch audit logs
        try:
            # Wait a bit for indexing/propagation if needed?
            # ServiceNow sys_audit is usually immediate but let's wait 1s
            await asyncio.sleep(2)
            
            audits = get_sys_audit(start_time_str, end_time_str)
            print(f"    Fetched {len(audits)} audit records")
        except Exception as e:
            print(f"    Error fetching audits: {e}")
            audits = []
            
        # Create new step with audits
        new_step = {
            "tool_name": tool_name,
            "parameters": parameters,
            "response": response,
            "audits": audits,
            "execution_time": {
                "start": start_time_str,
                "end": end_time_str
            }
        }
        new_workflow.append(new_step)
        
    # Save execution result
    output_file = output_dir / file_path.name
    with open(output_file, 'w') as f:
        json.dump(new_workflow, f, indent=2)
    print(f"  Saved execution trace to {output_file}")


async def main():
    parser = argparse.ArgumentParser(description="Run workflows and capture audit logs")
    parser.add_argument("--workflow-folder", type=str, required=True, help="Input workflow folder")
    parser.add_argument("--output-dir", type=str, required=True, help="Output directory for execution traces")
    parser.add_argument("--setup-auditing", action="store_true", help="Enable auditing for all tables before running")
    
    args = parser.parse_args()
    
    # Load env vars
    env_path = project_root / ".env"
    load_dotenv(env_path)
    sync_env_vars()
    
    # Setup auditing if requested
    if args.setup_auditing:
        print("Setting up auditing...")
        try:
            setup_auditing()
            print("Auditing setup complete.")
        except Exception as e:
            print(f"Warning: Failed to setup auditing: {e}")
    
    # Initialize MCP server
    username = os.getenv("SERVICENOW_USERNAME")
    password = os.getenv("SERVICENOW_PASSWORD")
    instance_url = os.getenv("SERVICENOW_INSTANCE_URL")
    
    if not all([username, password, instance_url]):
        print("Error: Missing required environment variables (SERVICENOW_...)")
        sys.exit(1)
        
    auth_config = AuthConfig(
        type=AuthType.BASIC,
        basic=BasicAuthConfig(username=username, password=password)
    )
    config = ServerConfig(instance_url=instance_url, auth=auth_config)
    mcp = ServiceNowMCP(config)
    
    workflow_folder = Path(args.workflow_folder)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    
    if not workflow_folder.exists():
        print(f"Error: Workflow folder {workflow_folder} does not exist.")
        sys.exit(1)
        
    files = sorted(list(workflow_folder.glob("*.json")))
    print(f"Found {len(files)} workflow files")
    
    for file_path in files:
        await process_workflow(file_path, output_dir, mcp)


if __name__ == "__main__":
    asyncio.run(main())

