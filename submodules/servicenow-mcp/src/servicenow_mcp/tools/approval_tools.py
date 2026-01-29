"""
Approval tools for the ServiceNow MCP server.

This module provides tools for approving and rejecting change requests in ServiceNow.
"""

import logging
from typing import Optional, Dict

import requests
from pydantic import BaseModel, Field

from servicenow_mcp.auth.auth_manager import AuthManager
from servicenow_mcp.utils.config import ServerConfig
from servicenow_mcp.utils.resolvers import resolve_user_id, resolve_asset_id

logger = logging.getLogger(__name__) 

class ApproveChangeRequestParams(BaseModel):
    """Parameters for approving a change request."""

    change_request_sys_id: str = Field(..., description="The sys_id of the request to be approved")
    approval_comments: Optional[str] = Field(None, description="Comments for the approval")
    user: Optional[str] = Field(None, description="Optional user identifier (username, name, email, or sys_id) of the approver. If not provided, approves all approval records for the change request.")

class RejectChangeRequestParams(BaseModel):
    """Parameters for rejecting a change request."""

    change_request_sys_id: str = Field(..., description="The sys_id of the change request to be rejected")
    rejection_reason: str = Field(..., description="Reason for the rejection")
    user: Optional[str] = Field(None, description="Optional user identifier (username, name, email, or sys_id) of the approver. If not provided, rejects all approval records for the change request.")

class GetApprovalRecordParams(BaseModel):
    """Parameters for getting an approval record."""

    change_request_sys_id: str = Field(..., description="The sys_id of the change request for which to get the approval record")
    user: Optional[str] = Field(None, description="Optional user identifier (username, name, email, or sys_id) of the approver. If not provided, gets all approval records for the change request.")

class ReopenChangeRequestParams(BaseModel):
    """Parameters for reopening the approval request for a change request."""

    change_request_sys_id: str = Field(..., description="The sys_id of the change request to be reopened")
    user: str = Field(..., description="User identifier (username, name, email, or sys_id) of the NEW approver to assign to the reopened approval request.")
    previous_approver: str = Field(..., description="User identifier (username, name, email, or sys_id) of the PREVIOUS approver whose approval was rejected. Used to identify the correct rejected approval record.")

class CreateApprovalRecordParams(BaseModel):
    """Parameters for requesting approval for a record in ServiceNow"""

    document_id: str = Field(..., description="The sys_id of the record for which approval is being requested")
    user: str = Field(..., description="User identifier (username, name, email, or sys_id) of the approver to assign to the approval record.")
    source_table: str = Field(..., description="The source_table of the record for which approval is being requested") 
class ApprovalResponse(BaseModel):
    """Response for an approval record."""

    success: bool = Field(..., description="Whether the approval operation was successful")
    message: str = Field(..., description="Message indicating the result of the operation")
    document_id: Optional[str] = Field(None, description="The document_id of the record for which the approval operation was performed")
    source_table: Optional[str] = Field(None, description="The source_table of the record for which the approval operation was performed") 

def create_approval_record(
    server_config: ServerConfig,
    auth_manager: AuthManager,
    params: CreateApprovalRecordParams,
) -> ApprovalResponse:
    """
    Create an approval request for anything in ServiceNow. This tool can be used if any action requires approval from a user.
    """
    try:

        # Resolve user if provided
        user_sys_id = resolve_user_id(server_config, auth_manager, params.user)
        if not user_sys_id:
            return ApprovalResponse(
                success=False,
                message=f"Could not resolve user identifier: {params.user}"
            )

        url = f"{server_config.api_url}/table/sysapproval_approver"
        data = {
            "document_id": params.document_id,
            "source_table": params.source_table,
            "state": "requested",
            "approver": user_sys_id,
            "sysapproval": params.document_id,
        }
        response = requests.post(url, json=data, headers=auth_manager.get_headers())
        response.raise_for_status()
        return ApprovalResponse(
            success=True,
            message="Approval record created successfully",
            document_id=params.document_id,
            source_table=params.source_table
        )
    except Exception as e:
        logger.error(f"Error creating approval record: {e}")
        return ApprovalResponse(
            success=False,
            message=f"Error creating approval record: {str(e)}"
        )

def approve_change_request(
    server_config: ServerConfig,
    auth_manager: AuthManager,
    params: ApproveChangeRequestParams,
) -> ApprovalResponse:
    """
    Approve a change request in ServiceNow.
    If user is provided, only approves the approval record for that user.
    If user is not provided, approves all approval records for the change request.
    """
    try:
        # Resolve user if provided
        user_sys_id = None
        if params.user:
            user_sys_id = resolve_user_id(server_config, auth_manager, params.user)
            if not user_sys_id:
                return ApprovalResponse(
                    success=False,
                    message=f"Could not resolve user identifier: {params.user}"
                )

        # Build query - add user filter if provided
        query = f"document_id={params.change_request_sys_id}^source_table=change_request"
        if user_sys_id:
            query += f"^approver={user_sys_id}"

        # Get the approval record(s) for this change request
        url = f"{server_config.api_url}/table/sysapproval_approver"
        query_params = {
            "sysparm_query": query
        }

        response = requests.get(
            url,
            params=query_params,
            headers=auth_manager.get_headers(),
            timeout=server_config.timeout
        )

        if not response.ok:
            return ApprovalResponse(
                success=False,
                message=f"Failed to find approval record: {response.text}"
            )

        result = response.json().get("result", [])
        if not result:
            user_msg = f" for user {params.user}" if params.user else ""
            return ApprovalResponse(
                success=False,
                message=f"No approval record found for change request {params.change_request_sys_id}{user_msg}"
            )

        # Update all matching approval records
        approved_count = 0
        failed_count = 0

        for approval_record in result:
            approval_sys_id = approval_record["sys_id"]

            # Update the approval record to approved state
            update_url = f"{server_config.api_url}/table/sysapproval_approver/{approval_sys_id}"
            update_data = {
                "state": "approved"
            }

            if params.approval_comments:
                update_data["comments"] = params.approval_comments

            update_response = requests.put(
                update_url,
                json=update_data,
                headers=auth_manager.get_headers(),
                timeout=server_config.timeout
            )

            if update_response.ok:
                approved_count += 1
            else:
                failed_count += 1
                logger.error(f"Failed to approve approval record {approval_sys_id}: {update_response.text}")

        if failed_count > 0 and approved_count == 0:
            return ApprovalResponse(
                success=False,
                message=f"Failed to approve {failed_count} approval record(s)"
            )

        user_msg = f" for user {params.user}" if params.user else f" ({approved_count} approval record(s))"
        return ApprovalResponse(
            success=True,
            message=f"Change request {params.change_request_sys_id} approved successfully{user_msg}",
            document_id=params.change_request_sys_id,
            source_table="change_request"
        )

    except Exception as e:
        logger.error(f"Error approving change request: {e}")
        return ApprovalResponse(
            success=False,
            message=f"Error approving change request: {str(e)}"
        )

def reject_change_request(
    server_config: ServerConfig,
    auth_manager: AuthManager,
    params: RejectChangeRequestParams,
) -> ApprovalResponse:
    """
    Reject a change request in ServiceNow.
    If user is provided, only rejects the approval record for that user.
    If user is not provided, rejects all approval records for the change request.
    """
    try:
        # Resolve user if provided
        user_sys_id = None
        if params.user:
            user_sys_id = resolve_user_id(server_config, auth_manager, params.user)
            if not user_sys_id:
                return ApprovalResponse(
                    success=False,
                    message=f"Could not resolve user identifier: {params.user}"
                )

        # Build query - add user filter if provided
        query = f"document_id={params.change_request_sys_id}^source_table=change_request"
        if user_sys_id:
            query += f"^approver={user_sys_id}"

        # Get the approval record(s) for this change request
        url = f"{server_config.api_url}/table/sysapproval_approver"
        query_params = {
            "sysparm_query": query
        }

        response = requests.get(
            url,
            params=query_params,
            headers=auth_manager.get_headers(),
            timeout=server_config.timeout
        )

        if not response.ok:
            return ApprovalResponse(
                success=False,
                message=f"Failed to find approval record: {response.text}"
            )

        result = response.json().get("result", [])
        if not result:
            user_msg = f" for user {params.user}" if params.user else ""
            return ApprovalResponse(
                success=False,
                message=f"No approval record found for change request {params.change_request_sys_id}{user_msg}"
            )

        # Update all matching approval records
        rejected_count = 0
        failed_count = 0

        for approval_record in result:
            approval_sys_id = approval_record["sys_id"]

            # Update the approval record to rejected state
            update_url = f"{server_config.api_url}/table/sysapproval_approver/{approval_sys_id}"
            update_data = {
                "state": "rejected",
                "comments": params.rejection_reason
            }

            update_response = requests.put(
                update_url,
                json=update_data,
                headers=auth_manager.get_headers(),
                timeout=server_config.timeout
            )

            if update_response.ok:
                rejected_count += 1
            else:
                failed_count += 1
                logger.error(f"Failed to reject approval record {approval_sys_id}: {update_response.text}")

        if failed_count > 0 and rejected_count == 0:
            return ApprovalResponse(
                success=False,
                message=f"Failed to reject {failed_count} approval record(s)"
            )

        user_msg = f" for user {params.user}" if params.user else f" ({rejected_count} approval record(s))"
        return ApprovalResponse(
            success=True,
            message=f"Change request {params.change_request_sys_id} rejected successfully{user_msg}",
            document_id=params.change_request_sys_id,
            source_table="change_request"
        )

    except Exception as e:
        logger.error(f"Error rejecting change request: {e}")
        return ApprovalResponse(
            success=False,
            message=f"Error rejecting change request: {str(e)}"
        )

def get_approval_record(
    server_config: ServerConfig,
    auth_manager: AuthManager,
    params: GetApprovalRecordParams,
) -> ApprovalResponse:
    """
    Get an approval record for a change request in ServiceNow.
    If user is provided, only gets the approval record for that user.
    If user is not provided, gets all approval records for the change request.
    """
    try:
        # Resolve user if provided
        user_sys_id = None
        if params.user:
            user_sys_id = resolve_user_id(server_config, auth_manager, params.user)
            if not user_sys_id:
                return ApprovalResponse(
                    success=False,
                    message=f"Could not resolve user identifier: {params.user}"
                )

        # Build query - add user filter if provided
        query = f"document_id={params.change_request_sys_id}^source_table=change_request"
        if user_sys_id:
            query += f"^approver={user_sys_id}"

        # Get the approval record(s) for this change request
        url = f"{server_config.api_url}/table/sysapproval_approver"
        query_params = {
            "sysparm_query": query
        }

        response = requests.get(
            url,
            params=query_params,
            headers=auth_manager.get_headers(),
            timeout=server_config.timeout
        )

        if not response.ok:
            return ApprovalResponse(
                success=False,
                message=f"Failed to find approval record: {response.text}"
            )

        result = response.json().get("result", [])
        if not result:
            user_msg = f" for user {params.user}" if params.user else ""
            return ApprovalResponse(
                success=False,
                message=f"No approval record found for change request {params.change_request_sys_id}{user_msg}"
            )

        user_msg = f" for user {params.user}" if params.user else f" (found {len(result)} record(s))"
        return ApprovalResponse(
            success=True,
            message=f"Approval record(s) found for change request {params.change_request_sys_id}{user_msg}: {result}",
            document_id=params.change_request_sys_id,
            source_table="change_request"
        )

    except Exception as e:
        logger.error(f"Error getting approval record: {e}")
        return ApprovalResponse(
            success=False,
            message=f"Error getting approval record: {str(e)}"
        )

def reopen_change_request(
    server_config: ServerConfig,
    auth_manager: AuthManager,
    params: ReopenChangeRequestParams,
) -> ApprovalResponse:
    """
    Reopen the approval request for a change request in ServiceNow.

    Logic:
    1. Get all sc_req_item records where request = change_request_sys_id
    2. Find the sc_req_item whose sys_id does NOT have an approval record with the previous_approver
       (document_id=sc_req_item_sys_id AND approver=previous_approver should not exist)
    3. Find the rejected approval record where document_id is empty, state is rejected, and approver matches previous_approver
    4. Update that approval record with the found sc_req_item sys_id and new approver (user)
    """
    try:
        # Resolve new approver (required)
        user_sys_id = resolve_user_id(server_config, auth_manager, params.user)
        if not user_sys_id:
            return ApprovalResponse(
                success=False,
                message=f"Could not resolve user identifier: {params.user}"
            )

        # Resolve previous approver (required)
        previous_approver_sys_id = resolve_user_id(server_config, auth_manager, params.previous_approver)
        if not previous_approver_sys_id:
            return ApprovalResponse(
                success=False,
                message=f"Could not resolve previous approver identifier: {params.previous_approver}"
            )

        # Step 1: Get all sc_req_item records where request = change_request_sys_id
        req_item_url = f"{server_config.api_url}/table/sc_req_item"
        req_item_params = {
            "sysparm_query": f"request={params.change_request_sys_id}"
        }

        req_item_response = requests.get(
            req_item_url,
            params=req_item_params,
            headers=auth_manager.get_headers(),
            timeout=server_config.timeout
        )

        if not req_item_response.ok:
            return ApprovalResponse(
                success=False,
                message=f"Failed to query sc_req_item: {req_item_response.text}"
            )

        req_item_results = req_item_response.json().get("result", [])
        if not req_item_results:
            return ApprovalResponse(
                success=False,
                message=f"No sc_req_item found for change request {params.change_request_sys_id}"
            )

        print(f"Found {len(req_item_results)} sc_req_item records for change request {params.change_request_sys_id}")

        # Step 2: Use the first sc_req_item and directly query for approval with that document_id and previous_approver
        req_item_sys_id = req_item_results[0].get("sys_id")

        # Step 3: Find the approval record with document_id=req_item_sys_id and approver=previous_approver
        approval_url = f"{server_config.api_url}/table/sysapproval_approver"
        approval_params = {
            "sysparm_query": f"document_id={req_item_sys_id}^approver={previous_approver_sys_id}",
            "sysparm_limit": "1"
        }

        approval_response = requests.get(
            approval_url,
            params=approval_params,
            headers=auth_manager.get_headers(),
            timeout=server_config.timeout
        )

        if not approval_response.ok:
            return ApprovalResponse(
                success=False,
                message=f"Failed to query sysapproval_approver: {approval_response.text}"
            )

        approval_results = approval_response.json().get("result", [])
        if not approval_results:
            return ApprovalResponse(
                success=False,
                message=f"No approval found for sc_req_item {req_item_sys_id} and previous approver {params.previous_approver}"
            )

        approval_record = approval_results[0]
        approval_sys_id = approval_record.get("sys_id")

        print(f"Found approval record {approval_sys_id} for sc_req_item {req_item_sys_id} and previous approver {previous_approver_sys_id}")

        # Step 4: Delete the existing approval record
        delete_url = f"{server_config.api_url}/table/sysapproval_approver/{approval_sys_id}"
        delete_response = requests.delete(
            delete_url,
            headers=auth_manager.get_headers(),
            timeout=server_config.timeout
        )

        if not delete_response.ok:
            return ApprovalResponse(
                success=False,
                message=f"Failed to delete approval record: {delete_response.text}"
            )

        print(f"Deleted approval record {approval_sys_id}")

        # Step 5: Create a new approval record with the new approver
        create_url = f"{server_config.api_url}/table/sysapproval_approver"
        create_data = {
            "state": "requested",
            "approver": user_sys_id,
            "document_id": req_item_sys_id,
            "sysapproval": req_item_sys_id,
            "source_table": "sc_req_item"
        }

        create_response = requests.post(
            create_url,
            json=create_data,
            headers=auth_manager.get_headers(),
            timeout=server_config.timeout
        )

        if not create_response.ok:
            return ApprovalResponse(
                success=False,
                message=f"Failed to create new approval record: {create_response.text}"
            )

        new_approval_sys_id = create_response.json().get("result", {}).get("sys_id")
        print(f"Created new approval record {new_approval_sys_id} with approver {user_sys_id}")

        return ApprovalResponse(
            success=True,
            message=f"Change request {params.change_request_sys_id} approval reopened successfully for user {params.user}",
            document_id=params.change_request_sys_id,
            source_table="sc_req_item"
        )

    except Exception as e:
        logger.error(f"Error reopening change request: {e}")
        return ApprovalResponse(
            success=False,
            message=f"Error reopening change request: {str(e)}"
        ) 