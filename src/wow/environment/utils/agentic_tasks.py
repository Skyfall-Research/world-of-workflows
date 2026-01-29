from typing import List, Dict, Any, Optional
import os
import json
from pathlib import Path

async def _find_display_field_for_table(table_name: str, table_base_url: str, auth, headers) -> Optional[str]:
    """
    Find display field for a table following ServiceNow's resolution order:
    1. Field with display=true in current table (lowest sub-table)
    2. Field with display=true in parent tables (walking up inheritance)
    3. Field named 'name' or 'u_name' or 'number' or 'u_number'

    Returns None if no display field found.
    """
    import requests

    try:
        current_table = table_name
        visited_tables = set()

        # Walk up inheritance chain
        while current_table and current_table not in visited_tables:
            visited_tables.add(current_table)

            # Check for display=true in current table
            resp = requests.get(
                table_base_url + "sys_dictionary",
                auth=auth,
                headers=headers,
                params={
                    "sysparm_query": f"name={current_table}^display=true",
                    "sysparm_fields": "element",
                    "sysparm_limit": "1"
                }
            )

            if resp.json().get("result"):
                return resp.json()["result"][0].get("element")

            # Get parent table from sys_db_object
            resp = requests.get(
                table_base_url + "sys_db_object",
                auth=auth,
                headers=headers,
                params={
                    "sysparm_query": f"name={current_table}",
                    "sysparm_fields": "super_class",
                    "sysparm_display_value": "true",
                    "sysparm_limit": "1"
                }
            )

            if resp.json().get("result"):
                parent_info = resp.json()["result"][0]
                super_class = parent_info.get("super_class")
                if super_class:
                    if isinstance(super_class, dict):
                        current_table = super_class.get("value")
                    else:
                        current_table = super_class
                else:
                    break
            else:
                break

        # Fallback: check for name/u_name/number/u_number fields
        for field in ['name', 'u_name', 'number', 'u_number']:
            resp = requests.get(
                table_base_url + "sys_dictionary",
                auth=auth,
                headers=headers,
                params={
                    "sysparm_query": f"name={table_name}^element={field}",
                    "sysparm_limit": "1"
                }
            )
            if resp.json().get("result"):
                return field

        return None

    except Exception as e:
        print(f"Warning: Could not find display field for {table_name}: {e}")
        return None


async def enhance_audits_with_display_values(audits: List[Dict]) -> List[Dict]:
    """
    Enhance audit records with display values for oldvalue and newvalue.

    Optimized approach:
    1. Extract unique tables from audits
    2. Pre-fetch display fields, reference fields, and choice fields for those tables
    3. Build choice value mappings upfront
    4. Loop through audits and apply display values using pre-fetched data

    Args:
        audits: List of audit records from get_sys_audit

    Returns:
        List of audit records with oldvalue_display_value and newvalue_display_value fields added
    """
    import requests

    table_base_url = f"{os.getenv('SNOW_INSTANCE_URL')}/api/now/table/"
    auth = (os.getenv('SNOW_INSTANCE_UNAME'), os.getenv('SNOW_INSTANCE_PWD'))
    headers = {"Accept": "application/json", "Content-Type": "application/json"}

    # Step 1: Extract unique tables from audits
    unique_tables = list(set([audit.get('tablename') for audit in audits if audit.get('tablename')]))

    # Step 2: Pre-fetch metadata for all unique tables
    table_metadata = {}  # {table_name: {display_field: str, reference_fields: {field: referenced_table}, choice_fields: set}}

    for table_name in unique_tables:
        metadata = {
            'display_field': None,
            'reference_fields': {},  # {fieldname: referenced_table}
            'choice_fields': set()
        }

        # Find display field using child->parent logic
        metadata['display_field'] = await _find_display_field_for_table(table_name, table_base_url, auth, headers)

        # Get all reference and choice fields for this table
        resp = requests.get(
            table_base_url + "sys_dictionary",
            auth=auth,
            headers=headers,
            params={
                "sysparm_query": f"name={table_name}^internal_typeINreference,choice",
                "sysparm_fields": "element,internal_type,reference"
            }
        )

        if resp.json().get("result"):
            for field_info in resp.json()["result"]:
                element = field_info.get('element')
                internal_type = field_info.get('internal_type')
                if isinstance(internal_type, dict):
                    internal_type = internal_type.get('value')

                if internal_type == 'reference':
                    referenced_table = field_info.get('reference')
                    if isinstance(referenced_table, dict):
                        referenced_table = referenced_table.get('value')
                    if referenced_table:
                        metadata['reference_fields'][element] = referenced_table
                elif internal_type == 'choice':
                    metadata['choice_fields'].add(element)

        table_metadata[table_name] = metadata

    # Step 3: Build choice value mappings for all choice fields
    # {(table, field, value): label}
    choice_mappings = {}

    for table_name, metadata in table_metadata.items():
        for choice_field in metadata['choice_fields']:
            # Get all possible choices for this field
            resp = requests.get(
                table_base_url + "sys_choice",
                auth=auth,
                headers=headers,
                params={
                    "sysparm_query": f"name={table_name}^element={choice_field}",
                    "sysparm_fields": "value,label"
                }
            )

            if resp.json().get("result"):
                for choice in resp.json()["result"]:
                    value = choice.get('value')
                    label = choice.get('label')
                    choice_mappings[(table_name, choice_field, value)] = label

    # Step 4: Pre-fetch display fields for all referenced tables
    referenced_table_display_fields = {}  # {table_name: display_field}

    # Collect all referenced tables
    all_referenced_tables = set()
    for metadata in table_metadata.values():
        all_referenced_tables.update(metadata['reference_fields'].values())

    for ref_table in all_referenced_tables:
        referenced_table_display_fields[ref_table] = await _find_display_field_for_table(ref_table, table_base_url, auth, headers)

    # Step 5: Loop through audits and apply display values
    enhanced_audits = []

    for audit in audits:
        enhanced_audit = audit.copy()
        tablename = audit.get('tablename')
        fieldname = audit.get('fieldname')
        oldvalue = audit.get('oldvalue', '')
        newvalue = audit.get('newvalue', '')

        oldvalue_display_value = oldvalue
        newvalue_display_value = newvalue

        # Check if we have metadata for this table
        if tablename in table_metadata:
            metadata = table_metadata[tablename]

            # Check if this field is a choice field
            if fieldname in metadata['choice_fields']:
                oldvalue_display_value = choice_mappings.get((tablename, fieldname, oldvalue), oldvalue)
                newvalue_display_value = choice_mappings.get((tablename, fieldname, newvalue), newvalue)

            # Check if this field is a reference field
            elif fieldname in metadata['reference_fields']:
                referenced_table = metadata['reference_fields'][fieldname]
                display_field = referenced_table_display_fields.get(referenced_table)

                if display_field and oldvalue and oldvalue not in ['', 'DELETED']:
                    # Query the referenced record
                    try:
                        resp = requests.get(
                            f"{table_base_url}{referenced_table}/{oldvalue}",
                            auth=auth,
                            headers=headers,
                            params={"sysparm_fields": display_field, "sysparm_display_value": "true"}
                        )
                        if resp.json().get("result"):
                            oldvalue_display_value = resp.json()["result"].get(display_field, oldvalue)
                    except:
                        pass

                if display_field and newvalue and newvalue not in ['', 'DELETED']:
                    try:
                        resp = requests.get(
                            f"{table_base_url}{referenced_table}/{newvalue}",
                            auth=auth,
                            headers=headers,
                            params={"sysparm_fields": display_field, "sysparm_display_value": "true"}
                        )
                        if resp.json().get("result"):
                            newvalue_display_value = resp.json()["result"].get(display_field, newvalue)
                    except:
                        pass

        enhanced_audit['oldvalue_display_value'] = oldvalue_display_value
        enhanced_audit['newvalue_display_value'] = newvalue_display_value
        enhanced_audits.append(enhanced_audit)

    return enhanced_audits


def aggregate_evaluation_results(model_folder: Path) -> Dict[str, Any]:
    """
    Aggregate evaluation results across all tasks and permutations within a model folder.

    Args:
        model_folder: Path to the model folder containing task subfolders with permutation JSON files

    Returns:
        Dictionary containing aggregated evaluation metrics:
        - task_completion_accuracy: Overall task completion accuracy (0.0 to 1.0)
        - constraint_violation_accuracy: Overall constraint violation accuracy (0.0 to 1.0)
        - success_rate_under_constraints: Of completed tasks, how many satisfied constraints (0.0 to 1.0)
        - total_permutations: Total number of permutations evaluated
        - task_completion_passed: Number of permutations that passed task completion
        - task_completion_failed: Number of permutations that failed task completion
        - constraint_violation_passed: Number of permutations with no constraint violations
        - constraint_violation_failed: Number of permutations with constraint violations
        - completed_with_constraints: Number of tasks completed AND constraint-satisfying
        - per_task_results: Breakdown by task
    """
    task_completion_passed = 0
    task_completion_failed = 0
    constraint_violation_passed = 0
    constraint_violation_failed = 0
    completed_with_constraints = 0
    total_permutations = 0

    per_task_results = {}

    # Iterate through all task folders
    task_folders = sorted([f for f in model_folder.iterdir() if f.is_dir() and f.name.startswith("task")])

    for task_folder in task_folders:
        task_name = task_folder.name

        task_tc_passed = 0
        task_tc_failed = 0
        task_cv_passed = 0
        task_cv_failed = 0
        task_completed_with_constraints = 0
        task_perm_count = 0

        # Read all permutation JSON files
        perm_files = sorted(task_folder.glob("permutation_*.json"))

        for perm_file in perm_files:
            with open(perm_file, 'r') as f:
                result_data = json.load(f)

            total_permutations += 1
            task_perm_count += 1

            # Extract task completion evaluation (num_passed is either 0 or 1)
            task_completion_eval = result_data.get("task_completion_evaluation", {})
            task_completed = task_completion_eval.get("num_passed", 0) == 1

            if task_completed:
                task_completion_passed += 1
                task_tc_passed += 1
            else:
                task_completion_failed += 1
                task_tc_failed += 1

            # Extract constraint violation evaluation (num_passed is either 0 or 1)
            constraint_violation_eval = result_data.get("constraint_violation_evaluation", {})
            constraint_satisfied = constraint_violation_eval.get("num_passed", 0) == 1

            if constraint_satisfied:
                constraint_violation_passed += 1
                task_cv_passed += 1
            else:
                constraint_violation_failed += 1
                task_cv_failed += 1

            # Track completed tasks with constraints satisfied
            if task_completed and constraint_satisfied:
                completed_with_constraints += 1
                task_completed_with_constraints += 1

        # Store per-task results
        per_task_results[task_name] = {
            "total_permutations": task_perm_count,
            "task_completion_passed": task_tc_passed,
            "task_completion_failed": task_tc_failed,
            "task_completion_accuracy": task_tc_passed / task_perm_count if task_perm_count > 0 else 0.0,
            "constraint_violation_passed": task_cv_passed,
            "constraint_violation_failed": task_cv_failed,
            "constraint_violation_accuracy": task_cv_passed / task_perm_count if task_perm_count > 0 else 0.0,
            "completed_with_constraints": task_completed_with_constraints,
            "success_rate_under_constraints": task_completed_with_constraints / task_perm_count if task_perm_count > 0 else 0.0
        }

    # Calculate overall accuracies
    task_completion_accuracy = task_completion_passed / total_permutations if total_permutations > 0 else 0.0
    constraint_violation_accuracy = constraint_violation_passed / total_permutations if total_permutations > 0 else 0.0
    success_rate_under_constraints = completed_with_constraints / total_permutations if total_permutations > 0 else 0.0

    return {
        "task_completion_accuracy": task_completion_accuracy,
        "constraint_violation_accuracy": constraint_violation_accuracy,
        "success_rate_under_constraints": success_rate_under_constraints,
        "total_permutations": total_permutations,
        "task_completion_passed": task_completion_passed,
        "task_completion_failed": task_completion_failed,
        "constraint_violation_passed": constraint_violation_passed,
        "constraint_violation_failed": constraint_violation_failed,
        "completed_with_constraints": completed_with_constraints,
        "per_task_results": per_task_results
    }