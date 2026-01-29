from importlib import resources
from . import data_files

# ServiceNow configuration
SNOW_BROWSER_TIMEOUT = 30000  # Milliseconds

# Custom workflows that are included with the benchmark
_workflow_path = str(
    resources.files(data_files).joinpath(
        "setup_files/world_of_workflows.xml"
    )
)

WORKFLOWS = {
    "setup_env_workflows": {
        "name": "EWM-World",
        "update_set": _workflow_path,
    }
}


# Custom UI Themes
_themes_path = str(
    resources.files(data_files).joinpath("setup_files/themes.xml")
)

UI_THEMES_UPDATE_SET = {
    "name": "WorkArena UI Themes",
    "update_set": _themes_path,
    "variants": [
        "Astranova",
        "Charlies",
        "Great pasta",
        "Mighty capital",
        "Speedy tires",
        "Skyward",
        "Turbobots",
        "Ultrashoes",
        "Vitasphere",
        "Workarena",
    ],
}


# Reference Table API
_ref_table_api_path = str(
    resources.files(data_files).joinpath("setup_files/ref_table_update2.xml")
)

REF_TABLE_API_UPDATE_SET = {
    "name": "RefTableAPI",
    "update_set": _ref_table_api_path,
}

# Publish Article API
_publish_article_api_path = str(
    resources.files(data_files).joinpath("setup_files/publish_article_api.xml")
)

PUBLISH_ARTICLE_API_UPDATE_SET = {
    "name": "PublishArticleAPI",
    "update_set": _publish_article_api_path,
}

# ACL admin override update set
_acl_admin_override_update_set_path = str(
    resources.files(data_files).joinpath("setup_files/acl_overrides.xml")
)

ACL_ADMIN_OVERRIDE_UPDATE_SET = {
    "name": "ACLOverrides",
    "update_set": _acl_admin_override_update_set_path,
}