#!/usr/bin/env python3
"""
Collect audit logs for workflows.

This script reads workflow execution traces and fetches corresponding audit logs
from ServiceNow for the records involved in the workflow.
"""

import json
import argparse
import sys
import re
import os
import asyncio
import httpx
from pathlib import Path
from typing import Set, Dict, List, Any
from dotenv import load_dotenv

# Add servicenow-mcp submodule to Python path
script_dir = Path(__file__).parent
# Go up from: src/wow/environment/sampling -> src/wow/environment -> src/wow -> src -> project_root
project_root = script_dir.parent.parent.parent.parent
servicenow_mcp_src = project_root / "submodules" / "servicenow-mcp" / "src"
if str(servicenow_mcp_src) not in sys.path:
    sys.path.insert(0, str(servicenow_mcp_src))

from servicenow_mcp.server import ServiceNowMCP
from servicenow_mcp.utils.config import (
    ServerConfig, 
    AuthConfig, 
    AuthType, 
    BasicAuthConfig
)


def extract_sys_ids(data: Any) -> Set[str]:
    """Recursively extract all 32-character hex strings (sys_ids) from data."""
    sys_ids = set()
    
    if isinstance(data, str):
        # Check if string is a sys_id
        if re.match(r'^[0-9a-f]{32}$', data):
            sys_ids.add(data)
        # Also try to parse as JSON in case it's a nested JSON string (like response)
        try:
            parsed = json.loads(data)
            if isinstance(parsed, (dict, list)):
                sys_ids.update(extract_sys_ids(parsed))
        except (json.JSONDecodeError, TypeError):
            pass
            
    elif isinstance(data, dict):
        for value in data.values():
            sys_ids.update(extract_sys_ids(value))
            
    elif isinstance(data, list):
        for item in data:
            sys_ids.update(extract_sys_ids(item))
            
    return sys_ids


async def process_workflow(
    file_path: Path, 
    output_dir: Path, 
    mcp: ServiceNowMCP
):
    """Process a single workflow file."""
    print(f"Processing {file_path.name}...")
    
    with open(file_path, 'r') as f:
        workflow = json.load(f)
        
    sys_ids = extract_sys_ids(workflow)
    print(f"  Found {len(sys_ids)} potential sys_ids")
    
    if not sys_ids:
        print("  No sys_ids found, skipping audit fetch.")
        audits = []
    else:
        headers = mcp.auth_manager.get_headers()
        instance_url = mcp.config.instance_url.rstrip('/')
        
        audits = []
        sys_ids_list = list(sys_ids)
        batch_size = 50
        
        async with httpx.AsyncClient() as client:
            for i in range(0, len(sys_ids_list), batch_size):
                batch = sys_ids_list[i:i+batch_size]
                # Query sys_audit table
                query = f"documentkeyIN{','.join(batch)}^ORDERBYsys_created_on"
                url = f"{instance_url}/api/now/table/sys_audit"
                
                try:
                    response = await client.get(
                        url, 
                        headers=headers, 
                        params={"sysparm_query": query, "sysparm_limit": 1000},
                        timeout=30.0
                    )
                    
                    if response.status_code == 200:
                        try:
                            data = response.json()
                            batch_audits = data.get('result', [])
                            audits.extend(batch_audits)
                        except json.JSONDecodeError as e:
                             print(f"  Error decoding JSON: {e}")
                             print(f"  Response content preview: {response.text[:200]}")
                    else:
                        print(f"  Error fetching audits (Status {response.status_code}): {response.text}")
                        
                except Exception as e:
                    print(f"  Error fetching audits for batch: {e}")

    # Save results
    file_stem = file_path.stem
    wf_output_dir = output_dir / file_stem
    wf_output_dir.mkdir(parents=True, exist_ok=True)
    
    output_file = wf_output_dir / "audits.json"
    with open(output_file, 'w') as f:
        json.dump(audits, f, indent=2)
    print(f"  Saved {len(audits)} audit records to {output_file}")


async def main():
    parser = argparse.ArgumentParser(description="Collect audit logs for workflows")
    parser.add_argument("--workflow-folder", type=str, required=True, help="Input workflow folder")
    parser.add_argument("--output-dir", type=str, required=True, help="Output directory for audit logs")
    
    args = parser.parse_args()
    
    # Load env vars from project root .env
    env_path = project_root / ".env"
    print(f"Loading environment variables from {env_path}")
    load_dotenv(env_path)
    
    # Construct ServerConfig from env vars
    instance_url = os.getenv("SERVICENOW_INSTANCE_URL")
    if not instance_url:
        print("Error: SERVICENOW_INSTANCE_URL environment variable not set.")
        sys.exit(1)
        
    username = os.getenv("SERVICENOW_USERNAME")
    password = os.getenv("SERVICENOW_PASSWORD")
    
    if not username or not password:
        print("Error: SERVICENOW_USERNAME or SERVICENOW_PASSWORD environment variable not set.")
        sys.exit(1)
        
    auth_config = AuthConfig(
        type=AuthType.BASIC,
        basic=BasicAuthConfig(username=username, password=password)
    )
    
    config = ServerConfig(
        instance_url=instance_url,
        auth=auth_config
    )
    
    # Initialize MCP server to get auth manager
    mcp = ServiceNowMCP(config)
    
    workflow_folder = Path(args.workflow_folder)
    output_dir = Path(args.output_dir)
    
    if not workflow_folder.exists():
        print(f"Error: Workflow folder {workflow_folder} does not exist.")
        sys.exit(1)
        
    output_dir.mkdir(parents=True, exist_ok=True)
    
    files = sorted(list(workflow_folder.glob("*.json")))
    print(f"Found {len(files)} workflow files in {workflow_folder}")
    
    for file_path in files:
        await process_workflow(file_path, output_dir, mcp)


if __name__ == "__main__":
    asyncio.run(main())
