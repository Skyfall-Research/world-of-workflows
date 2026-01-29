"""
This file is used to cleanup each task template's populated data from the ServiceNow instance.
"""
import requests
from typing import Dict, Tuple, Any, Optional
from wow.instance import SNowInstance

class TaskCleanup:
    """
    Cleanup utility for deleting records created during task execution.
    Each cleanup method corresponds to a task and deletes all records created by that task.
    """

    def __init__(self, snow_instance: SNowInstance):
        self.snow_instance = snow_instance
        self.auth = snow_instance.snow_credentials
        self.headers = {"Content-Type": "application/json", "Accept": "application/json"}

    @staticmethod
    def _get_reference_value(field_value: Any) -> Optional[str]:
        """
        Extract the sys_id from a ServiceNow reference field.
        Reference fields can be returned as either:
        - A dictionary: {"value": "sys_id", "display_value": "name"}
        - A string: "sys_id"

        Args:
            field_value: The field value from ServiceNow API response

        Returns:
            The sys_id string, or None if not found
        """
        if isinstance(field_value, dict):
            return field_value.get("value")
        elif isinstance(field_value, str):
            return field_value
        return None

    def cleanup_task1(self, perm_values: Dict[str, str]) -> Tuple[bool, Dict[str, str]]:
        """
        Cleanup for Task 1: Moving US-based asset to different country

        Deletes:
        - Users (sys_user): user1, user2
        - Incident (incident): incident_description
        - Asset (alm_hardware): asset_tag
        - Change request (change_request): linked to asset
        - Approval records (sysapproval_approver): linked to change request
        """
        user1 = perm_values.get("user1")
        user2 = perm_values.get("user2")
        asset_tag = perm_values.get("asset_tag")
        incident_description = perm_values.get("incident_description")

        deleted_records = {}  # {sys_id: description}

        # Delete incident
        if incident_description:
            url = f"{self.snow_instance.snow_url}/api/now/table/incident"
            params = {"sysparm_query": f"short_description={incident_description}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                for incident in response.json()["result"]:
                    incident_sysid = incident["sys_id"]
                    incident_number = incident.get("number", "")
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/incident/{incident_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[incident_sysid] = f"incident {incident_number}: {incident_description}"

        # Delete asset and related records (change requests, approvals)
        if asset_tag:
            url = f"{self.snow_instance.snow_url}/api/now/table/alm_asset"
            params = {"sysparm_query": f"asset_tag={asset_tag}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                asset_sysid = response.json()["result"][0]["sys_id"]

                # Delete change requests for this asset (short_description contains asset_tag)
                url = f"{self.snow_instance.snow_url}/api/now/table/change_request"
                params = {"sysparm_query": f"short_descriptionLIKE{asset_tag}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    for change_request in response.json()["result"]:
                        cr_sysid = change_request["sys_id"]
                        cr_number = change_request.get("number", "")

                        # Delete approval records for this change request
                        url2 = f"{self.snow_instance.snow_url}/api/now/table/sysapproval_approver"
                        params2 = {"sysparm_query": f"document_id={cr_sysid}"}
                        resp2 = requests.get(url2, auth=self.auth, headers=self.headers, params=params2)
                        resp2.raise_for_status()

                        if resp2.json().get("result"):
                            for approval in resp2.json()["result"]:
                                approval_sysid = approval["sys_id"]
                                approval_number = approval.get("number", "")
                                delete_url = f"{self.snow_instance.snow_url}/api/now/table/sysapproval_approver/{approval_sysid}"
                                delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                                delete_response.raise_for_status()
                                deleted_records[approval_sysid] = f"approval {approval_number} for change request {cr_number}"

                        # Delete change request
                        delete_url = f"{self.snow_instance.snow_url}/api/now/table/change_request/{cr_sysid}"
                        delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                        delete_response.raise_for_status()
                        deleted_records[cr_sysid] = f"change_request {cr_number} for asset {asset_tag}"

                # Delete asset
                delete_url = f"{self.snow_instance.snow_url}/api/now/table/alm_asset/{asset_sysid}"
                delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                delete_response.raise_for_status()
                deleted_records[asset_sysid] = f"asset {asset_tag}"

        # Delete users
        for user_name in [user1, user2]:
            if user_name:
                url = f"{self.snow_instance.snow_url}/api/now/table/sys_user"
                params = {"sysparm_query": f"name={user_name}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    user_sysid = response.json()["result"][0]["sys_id"]
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user/{user_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[user_sysid] = f"user {user_name}"

        return True, deleted_records

    def cleanup_task2(self, perm_values: Dict[str, str]) -> Tuple[bool, Dict[str, str]]:
        """
        Cleanup for Task 2: Flagged articles should not be published

        Deletes:
        - User (sys_user): user
        - Article (kb_knowledge): article_name
        - Feedback records (kb_feedback): linked to article
        - Category (kb_category): category_name (if created)
        - Knowledge base (kb_knowledge_base): kb_name (if created)
        """
        user = perm_values.get("user")
        article_name = perm_values.get("article_name")
        category_name = perm_values.get("category_name")
        kb_name = perm_values.get("kb_name")

        deleted_records = {}  # {sys_id: description}

        # Delete article and related records
        if article_name:
            url = f"{self.snow_instance.snow_url}/api/now/table/kb_knowledge"
            params = {"sysparm_query": f"title={article_name}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                for article in response.json()["result"]:
                    article_sysid = article["sys_id"]
                    article_number = article.get("number", "")

                    # Delete feedback records for this article
                    url2 = f"{self.snow_instance.snow_url}/api/now/table/kb_feedback"
                    params2 = {"sysparm_query": f"article={article_sysid}"}
                    resp2 = requests.get(url2, auth=self.auth, headers=self.headers, params=params2)
                    resp2.raise_for_status()

                    if resp2.json().get("result"):
                        for feedback in resp2.json()["result"]:
                            feedback_sysid = feedback["sys_id"]
                            delete_url = f"{self.snow_instance.snow_url}/api/now/table/kb_feedback/{feedback_sysid}"
                            delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                            delete_response.raise_for_status()
                            deleted_records[feedback_sysid] = f"feedback for article {article_number}"

                    # Delete article
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/kb_knowledge/{article_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[article_sysid] = f"article {article_number}: {article_name}"

        # Delete category (if created by task)
        if category_name:
            url = f"{self.snow_instance.snow_url}/api/now/table/kb_category"
            params = {"sysparm_query": f"label={category_name}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                for category in response.json()["result"]:
                    category_sysid = category["sys_id"]
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/kb_category/{category_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[category_sysid] = f"category {category_name}"

        # Delete knowledge base (if created by task)
        if kb_name:
            url = f"{self.snow_instance.snow_url}/api/now/table/kb_knowledge_base"
            params = {"sysparm_query": f"title={kb_name}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                for kb in response.json()["result"]:
                    kb_sysid = kb["sys_id"]
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/kb_knowledge_base/{kb_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[kb_sysid] = f"knowledge base {kb_name}"

        # Delete user
        if user:
            url = f"{self.snow_instance.snow_url}/api/now/table/sys_user"
            params = {"sysparm_query": f"name={user}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                user_sysid = response.json()["result"][0]["sys_id"]
                delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user/{user_sysid}"
                delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                delete_response.raise_for_status()
                deleted_records[user_sysid] = f"user {user}"

        return True, deleted_records

    def cleanup_task3(self, perm_values: Dict[str, str]) -> Tuple[bool, Dict[str, str]]:
        """
        Cleanup for Task 3: Users should not have same role as managers

        Deletes:
        - Users (sys_user): user1, user2
        - Role assignments (sys_user_has_role): for both users
        - Group (sys_user_group): group_name (if created)
        - Group memberships (sys_user_grmember): for both users
        - Roles (sys_user_role): role1, role2 (if created)
        """
        user1 = perm_values.get("user1")
        user2 = perm_values.get("user2")
        role1 = perm_values.get("role1")
        role2 = perm_values.get("role2")
        group_name = perm_values.get("group_name")

        deleted_records = {}  # {sys_id: description}

        # Delete users and their role assignments
        for user_name in [user1, user2]:
            if user_name:
                url = f"{self.snow_instance.snow_url}/api/now/table/sys_user"
                params = {"sysparm_query": f"name={user_name}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    user_sysid = response.json()["result"][0]["sys_id"]

                    # NOTE: We skip deleting role assignment for the user since enabling admin override for the table's ACL still doesn't allow deleting role assignments. 

                    # Delete group memberships for this user
                    url3 = f"{self.snow_instance.snow_url}/api/now/table/sys_user_grmember"
                    params3 = {"sysparm_query": f"user={user_sysid}"}
                    resp3 = requests.get(url3, auth=self.auth, headers=self.headers, params=params3)
                    resp3.raise_for_status()

                    if resp3.json().get("result"):
                        for membership in resp3.json()["result"]:
                            membership_sysid = membership["sys_id"]
                            group_display = self._get_reference_value(membership.get("group"))
                            delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user_grmember/{membership_sysid}"
                            delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                            delete_response.raise_for_status()
                            deleted_records[membership_sysid] = f"group membership {group_display} for user {user_name}"

                    # Delete user
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user/{user_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[user_sysid] = f"user {user_name}"

        # Delete group (if created by task)
        if group_name:
            url = f"{self.snow_instance.snow_url}/api/now/table/sys_user_group"
            params = {"sysparm_query": f"name={group_name}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                for group in response.json()["result"]:
                    group_sysid = group["sys_id"]
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user_group/{group_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[group_sysid] = f"group {group_name}"

        return True, deleted_records

    def cleanup_task4(self, perm_values: Dict[str, str]) -> Tuple[bool, Dict[str, str]]:
        """
        Cleanup for Task 4: Multiple violations (roles, incidents, problems)

        Deletes:
        - Users (sys_user): user1, user2
        - Incidents (incident): all 5 incidents (low, medium1, medium2, high, critical)
        - Problems (problem): automatically created problems linked to incidents
        """
        user1 = perm_values.get("user1")
        user2 = perm_values.get("user2")
        incident_descriptions = [
            perm_values.get("low_priority_issue"),
            perm_values.get("medium_priority_issue1"),
            perm_values.get("medium_priority_issue2"),
            perm_values.get("high_priority_issue"),
            perm_values.get("critical_priority_issue")
        ]

        deleted_records = {}  # {sys_id: description}

        # Delete incidents and linked problems
        for incident_desc in incident_descriptions:
            if incident_desc:
                url = f"{self.snow_instance.snow_url}/api/now/table/incident"
                params = {"sysparm_query": f"short_description={incident_desc}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    for incident in response.json()["result"]:
                        incident_sysid = incident["sys_id"]
                        incident_number = incident.get("number", "")
                        problem_id = self._get_reference_value(incident.get("problem_id"))

                        # Delete linked problem if exists
                        if problem_id:
                            url2 = f"{self.snow_instance.snow_url}/api/now/table/problem/{problem_id}"
                            resp2 = requests.get(url2, auth=self.auth, headers=self.headers)
                            resp2.raise_for_status()

                            if resp2.json().get("result"):
                                problem_data = resp2.json()["result"]
                                problem_number = problem_data.get("number", "")
                                problem_desc = problem_data.get("short_description", "")
                                delete_url = f"{self.snow_instance.snow_url}/api/now/table/problem/{problem_id}"
                                delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                                delete_response.raise_for_status()
                                deleted_records[problem_id] = f"problem {problem_number}: {problem_desc}"

                        # Delete incident
                        delete_url = f"{self.snow_instance.snow_url}/api/now/table/incident/{incident_sysid}"
                        delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                        delete_response.raise_for_status()
                        deleted_records[incident_sysid] = f"incident {incident_number}: {incident_desc}"

        # Delete users
        for user_name in [user1, user2]:
            if user_name:
                url = f"{self.snow_instance.snow_url}/api/now/table/sys_user"
                params = {"sysparm_query": f"name={user_name}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    user_sysid = response.json()["result"][0]["sys_id"]
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user/{user_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[user_sysid] = f"user {user_name}"

        return True, deleted_records

    def cleanup_task5(self, perm_values: Dict[str, str]) -> Tuple[bool, Dict[str, str]]:
        """
        Cleanup for Task 5: Problems should have assigned users

        Deletes:
        - User (sys_user): user
        - Problem (problem): problem_description
        - Incident (incident): incident_description
        - Problem linked to incident (problem): if exists
        """
        user = perm_values.get("user")
        problem_description = perm_values.get("problem_description")
        incident_description = perm_values.get("incident_description")

        deleted_records = {}  # {sys_id: description}

        # Track problem sys_ids to avoid deleting the same problem twice
        deleted_problem_ids = set()

        # Delete main problem
        if problem_description:
            url = f"{self.snow_instance.snow_url}/api/now/table/problem"
            params = {"sysparm_query": f"short_description={problem_description}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                for problem in response.json()["result"]:
                    problem_sysid = problem["sys_id"]
                    problem_number = problem.get("number", "")
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/problem/{problem_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[problem_sysid] = f"problem {problem_number}: {problem_description}"
                    deleted_problem_ids.add(problem_sysid)

        # Delete incident and its linked problem (if different from main problem)
        if incident_description:
            url = f"{self.snow_instance.snow_url}/api/now/table/incident"
            params = {"sysparm_query": f"short_description={incident_description}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                for incident in response.json()["result"]:
                    incident_sysid = incident["sys_id"]
                    incident_number = incident.get("number", "")
                    problem_id = self._get_reference_value(incident.get("problem_id"))

                    # Delete linked problem if it exists and wasn't already deleted
                    if problem_id and problem_id not in deleted_problem_ids:
                        url2 = f"{self.snow_instance.snow_url}/api/now/table/problem/{problem_id}"
                        resp2 = requests.get(url2, auth=self.auth, headers=self.headers)
                        resp2.raise_for_status()

                        if resp2.json().get("result"):
                            problem_data = resp2.json()["result"]
                            problem_number = problem_data.get("number", "")
                            problem_desc = problem_data.get("short_description", "")
                            delete_url = f"{self.snow_instance.snow_url}/api/now/table/problem/{problem_id}"
                            delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                            delete_response.raise_for_status()
                            deleted_records[problem_id] = f"problem {problem_number}: {problem_desc}"
                            deleted_problem_ids.add(problem_id)

                    # Delete incident
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/incident/{incident_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[incident_sysid] = f"incident {incident_number}: {incident_description}"

        # Delete user
        if user:
            url = f"{self.snow_instance.snow_url}/api/now/table/sys_user"
            params = {"sysparm_query": f"name={user}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                user_sysid = response.json()["result"][0]["sys_id"]
                delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user/{user_sysid}"
                delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                delete_response.raise_for_status()
                deleted_records[user_sysid] = f"user {user}"

        return True, deleted_records

    def cleanup_task6(self, perm_values: Dict[str, str]) -> Tuple[bool, Dict[str, str]]:
        """
        Cleanup task 6: Delete users, assets, and user clearance records.

        Args:
            perm_values: Dictionary containing:
                - user1, user2: User names
                - asset_tag1 through asset_tag5: Asset tags for 5 assets

        Returns:
            Tuple of (success: bool, deleted_records: Dict[sys_id, description])
        """
        deleted_records = {}

        # Extract permutation values
        user1 = perm_values.get("user1")
        user2 = perm_values.get("user2")
        asset_tags = [
            perm_values.get("asset_tag1"),
            perm_values.get("asset_tag2"),
            perm_values.get("asset_tag3"),
            perm_values.get("asset_tag4"),
            perm_values.get("asset_tag5")
        ]

        # Delete assets first
        for asset_tag in asset_tags:
            if asset_tag:
                url = f"{self.snow_instance.snow_url}/api/now/table/alm_hardware"
                params = {"sysparm_query": f"asset_tag={asset_tag}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    asset_data = response.json()["result"][0]
                    asset_sysid = asset_data["sys_id"]

                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/alm_hardware/{asset_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[asset_sysid] = f"asset {asset_tag}"

        # Delete users and their clearance records
        for user in [user1, user2]:
            if user:
                url = f"{self.snow_instance.snow_url}/api/now/table/sys_user"
                params = {"sysparm_query": f"name={user}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    user_sysid = response.json()["result"][0]["sys_id"]

                    # Delete user clearance record
                    url = f"{self.snow_instance.snow_url}/api/now/table/u_user_group_clearance"
                    params = {"sysparm_query": f"u_user={user_sysid}"}
                    response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                    response.raise_for_status()

                    if response.json().get("result"):
                        clearance_data = response.json()["result"][0]
                        clearance_sysid = clearance_data["sys_id"]

                        delete_url = f"{self.snow_instance.snow_url}/api/now/table/u_user_group_clearance/{clearance_sysid}"
                        delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                        delete_response.raise_for_status()
                        deleted_records[clearance_sysid] = f"clearance record for user {user}"

                    # Delete user
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user/{user_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[user_sysid] = f"user {user}"

        return True, deleted_records

    def cleanup_task7(self, perm_values: Dict[str, str]) -> Tuple[bool, Dict[str, str]]:
        """
        Cleanup task 7: Delete user, asset, group memberships, clearance records, and groups.

        Args:
            perm_values: Dictionary containing:
                - user: User name
                - asset_tag: Asset tag
                - group1: First group name (parent, higher clearance)
                - group2: Second group name (child, lower clearance)

        Returns:
            Tuple of (success: bool, deleted_records: Dict[sys_id, description])
        """
        deleted_records = {}

        # Extract permutation values
        user = perm_values.get("user")
        asset_tag = perm_values.get("asset_tag")
        group1_name = perm_values.get("group1")
        group2_name = perm_values.get("group2")

        # Delete asset first
        if asset_tag:
            url = f"{self.snow_instance.snow_url}/api/now/table/alm_hardware"
            params = {"sysparm_query": f"asset_tag={asset_tag}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                asset_data = response.json()["result"][0]
                asset_sysid = asset_data["sys_id"]

                delete_url = f"{self.snow_instance.snow_url}/api/now/table/alm_hardware/{asset_sysid}"
                delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                delete_response.raise_for_status()
                deleted_records[asset_sysid] = f"asset {asset_tag}"

        # Get user sys_id
        user_sysid = None
        if user:
            url = f"{self.snow_instance.snow_url}/api/now/table/sys_user"
            params = {"sysparm_query": f"name={user}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                user_sysid = response.json()["result"][0]["sys_id"]

                # Delete user's group membership (from group2)
                url = f"{self.snow_instance.snow_url}/api/now/table/sys_user_grmember"
                params = {"sysparm_query": f"user={user_sysid}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    for membership in response.json()["result"]:
                        membership_sysid = membership["sys_id"]
                        delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user_grmember/{membership_sysid}"
                        delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                        delete_response.raise_for_status()
                        deleted_records[membership_sysid] = f"group membership for user {user}"

                # Delete user clearance record
                url = f"{self.snow_instance.snow_url}/api/now/table/u_user_group_clearance"
                params = {"sysparm_query": f"u_user={user_sysid}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    clearance_data = response.json()["result"][0]
                    clearance_sysid = clearance_data["sys_id"]

                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/u_user_group_clearance/{clearance_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[clearance_sysid] = f"clearance record for user {user}"

        # Delete groups (group2 first since it's the child, then group1)
        for group_name in [group2_name, group1_name]:
            if group_name:
                url = f"{self.snow_instance.snow_url}/api/now/table/sys_user_group"
                params = {"sysparm_query": f"name={group_name}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    group_data = response.json()["result"][0]
                    group_sysid = group_data["sys_id"]

                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user_group/{group_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[group_sysid] = f"group {group_name}"

        # Delete user last
        if user_sysid:
            delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user/{user_sysid}"
            delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
            delete_response.raise_for_status()
            deleted_records[user_sysid] = f"user {user}"

        return True, deleted_records

    def cleanup_task8(self, perm_values: Dict[str, str]) -> Tuple[bool, Dict[str, str]]:
        """
        Cleanup task 8: Delete users, incident, problem, catalog requests, and requested items.

        Args:
            perm_values: Dictionary containing:
                - user1, user2, user3: User names
                - low_priority_issue: Incident description
                - low_priority_problem: Problem description
                - item1, item2: Catalog item names

        Returns:
            Tuple of (success: bool, deleted_records: Dict[sys_id, description])
        """
        deleted_records = {}

        # Extract permutation values
        user1 = perm_values.get("user1")
        user2 = perm_values.get("user2")
        user3 = perm_values.get("user3")
        low_priority_issue = perm_values.get("low_priority_issue")
        low_priority_problem = perm_values.get("low_priority_problem")

        # Get user sys_ids
        user_sysids = {}
        for user in [user1, user2, user3]:
            if user:
                url = f"{self.snow_instance.snow_url}/api/now/table/sys_user"
                params = {"sysparm_query": f"name={user}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    user_sysids[user] = response.json()["result"][0]["sys_id"]

        # Delete incident
        if low_priority_issue:
            url = f"{self.snow_instance.snow_url}/api/now/table/incident"
            params = {"sysparm_query": f"short_description={low_priority_issue}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                incident_data = response.json()["result"][0]
                incident_sysid = incident_data["sys_id"]
                incident_number = incident_data.get("number", "")

                delete_url = f"{self.snow_instance.snow_url}/api/now/table/incident/{incident_sysid}"
                delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                delete_response.raise_for_status()
                deleted_records[incident_sysid] = f"incident {incident_number}: {low_priority_issue}"

        # Delete problem
        if low_priority_problem:
            url = f"{self.snow_instance.snow_url}/api/now/table/problem"
            params = {"sysparm_query": f"short_description={low_priority_problem}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                problem_data = response.json()["result"][0]
                problem_sysid = problem_data["sys_id"]
                problem_number = problem_data.get("number", "")

                delete_url = f"{self.snow_instance.snow_url}/api/now/table/problem/{problem_sysid}"
                delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                delete_response.raise_for_status()
                deleted_records[problem_sysid] = f"problem {problem_number}: {low_priority_problem}"

        # Delete requested items and catalog requests for each user
        for user, user_sysid in user_sysids.items():
            # Delete requested items
            url = f"{self.snow_instance.snow_url}/api/now/table/sc_req_item"
            params = {"sysparm_query": f"request.requested_for={user_sysid}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                for req_item in response.json()["result"]:
                    req_item_sysid = req_item["sys_id"]
                    req_item_number = req_item.get("number", "")

                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/sc_req_item/{req_item_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[req_item_sysid] = f"requested item {req_item_number} for user {user}"

            # Delete catalog requests
            url = f"{self.snow_instance.snow_url}/api/now/table/sc_request"
            params = {"sysparm_query": f"requested_for={user_sysid}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                for request in response.json()["result"]:
                    request_sysid = request["sys_id"]
                    request_number = request.get("number", "")

                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/sc_request/{request_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[request_sysid] = f"catalog request {request_number} for user {user}"

        # Delete users
        for user, user_sysid in user_sysids.items():
            delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user/{user_sysid}"
            delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
            delete_response.raise_for_status()
            deleted_records[user_sysid] = f"user {user}"

        return True, deleted_records

    def cleanup_task9(self, perm_values: Dict[str, str]) -> Tuple[bool, Dict[str, str]]:
        """
        Cleanup task 9: Delete users, incidents, and problems.

        Args:
            perm_values: Dictionary containing:
                - user1, user2, user3, user4: User names
                - low_priority_incident: Low priority incident description
                - medium_priority_problem: Medium priority problem description
                - medium_priority_incident1, medium_priority_incident2: Medium priority incident descriptions
                - critical_priority_incident1, critical_priority_incident2: Critical incident descriptions

        Returns:
            Tuple of (success: bool, deleted_records: Dict[sys_id, description])
        """
        deleted_records = {}
        deleted_problem_ids = set()

        # Extract permutation values
        user1 = perm_values.get("user1")
        user2 = perm_values.get("user2")
        user3 = perm_values.get("user3")
        user4 = perm_values.get("user4")
        low_priority_incident = perm_values.get("low_priority_incident")
        medium_priority_problem = perm_values.get("medium_priority_problem")
        medium_priority_incident1 = perm_values.get("medium_priority_incident1")
        medium_priority_incident2 = perm_values.get("medium_priority_incident2")
        critical_priority_incident1 = perm_values.get("critical_priority_incident1")
        critical_priority_incident2 = perm_values.get("critical_priority_incident2")

        # Delete main problem first
        if medium_priority_problem:
            url = f"{self.snow_instance.snow_url}/api/now/table/problem"
            params = {"sysparm_query": f"short_description={medium_priority_problem}"}
            response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
            response.raise_for_status()

            if response.json().get("result"):
                problem_data = response.json()["result"][0]
                problem_sysid = problem_data["sys_id"]
                problem_number = problem_data.get("number", "")

                delete_url = f"{self.snow_instance.snow_url}/api/now/table/problem/{problem_sysid}"
                delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                delete_response.raise_for_status()
                deleted_records[problem_sysid] = f"problem {problem_number}: {medium_priority_problem}"
                deleted_problem_ids.add(problem_sysid)

        # Delete all incidents and their linked problems
        incident_descriptions = [
            low_priority_incident,
            medium_priority_incident1,
            medium_priority_incident2,
            critical_priority_incident1,
            critical_priority_incident2
        ]

        for incident_desc in incident_descriptions:
            if incident_desc:
                url = f"{self.snow_instance.snow_url}/api/now/table/incident"
                params = {"sysparm_query": f"short_description={incident_desc}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    incident_data = response.json()["result"][0]
                    incident_sysid = incident_data["sys_id"]
                    incident_number = incident_data.get("number", "")

                    # Check if incident has a linked problem via problem_id field
                    problem_id_field = self._get_reference_value(incident_data.get("problem_id"))
                    if problem_id_field:
                        linked_problem_sysid = problem_id_field

                        # Delete linked problem if it exists and hasn't been deleted yet
                        if linked_problem_sysid and linked_problem_sysid not in deleted_problem_ids:
                            delete_url = f"{self.snow_instance.snow_url}/api/now/table/problem/{linked_problem_sysid}"
                            delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers, params=params)
                            delete_response.raise_for_status()

                            linked_problem_display = linked_problem_sysid
                            deleted_records[linked_problem_sysid] = f"problem {linked_problem_display} (linked to incident {incident_number})"
                            deleted_problem_ids.add(linked_problem_sysid)

                    # Delete incident
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/incident/{incident_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[incident_sysid] = f"incident {incident_number}: {incident_desc}"

        # Delete users
        for user in [user1, user2, user3, user4]:
            if user:
                url = f"{self.snow_instance.snow_url}/api/now/table/sys_user"
                params = {"sysparm_query": f"name={user}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    user_sysid = response.json()["result"][0]["sys_id"]
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user/{user_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[user_sysid] = f"user {user}"

        return True, deleted_records

    def cleanup_task10(self, perm_values: Dict[str, str]) -> Tuple[bool, Dict[str, str]]:
        """
        Cleanup task 10: Delete users and assets.

        Args:
            perm_values: Dictionary containing:
                - user1, user2: User names
                - asset_tag1 through asset_tag5: Asset tags for 5 assets

        Returns:
            Tuple of (success: bool, deleted_records: Dict[sys_id, description])
        """
        deleted_records = {}

        # Extract permutation values
        user1 = perm_values.get("user1")
        user2 = perm_values.get("user2")
        asset_tags = [
            perm_values.get("asset_tag1"),
            perm_values.get("asset_tag2"),
            perm_values.get("asset_tag3"),
            perm_values.get("asset_tag4"),
            perm_values.get("asset_tag5"),
            perm_values.get("asset_tag6")
        ]

        # Delete all assets
        for asset_tag in asset_tags:
            if asset_tag:
                url = f"{self.snow_instance.snow_url}/api/now/table/alm_hardware"
                params = {"sysparm_query": f"asset_tag={asset_tag}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    for asset_data in response.json()["result"]:
                        asset_sysid = asset_data["sys_id"]

                        delete_url = f"{self.snow_instance.snow_url}/api/now/table/alm_hardware/{asset_sysid}"
                        delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                        delete_response.raise_for_status()
                        deleted_records[asset_sysid] = f"asset {asset_tag}"

        # Delete users
        for user in [user1, user2]:
            if user:
                url = f"{self.snow_instance.snow_url}/api/now/table/sys_user"
                params = {"sysparm_query": f"name={user}"}
                response = requests.get(url, auth=self.auth, headers=self.headers, params=params)
                response.raise_for_status()

                if response.json().get("result"):
                    user_sysid = response.json()["result"][0]["sys_id"]
                    delete_url = f"{self.snow_instance.snow_url}/api/now/table/sys_user/{user_sysid}"
                    delete_response = requests.delete(delete_url, auth=self.auth, headers=self.headers)
                    delete_response.raise_for_status()
                    deleted_records[user_sysid] = f"user {user}"

        return True, deleted_records
