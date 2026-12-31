"""Snapshot of the GraphQL schemas (SDL) committed in the repository.

`flask export_graphql_schemas` writes the files; the test
`app.tests.test_graphql_schema_snapshot` fails when they are out of date,
so any change to the API contract shows up in the pull request diff.
"""

from pathlib import Path

SNAPSHOT_DIR = Path(__file__).resolve().parents[2] / "graphql_schemas"


def get_schemas():
    from app.controllers import (
        graphql_schema,
        private_graphql_schema,
        protected_graphql_schema,
    )

    return {
        "public": graphql_schema,
        "private": private_graphql_schema,
        "protected": protected_graphql_schema,
    }


def snapshot_path(name):
    return SNAPSHOT_DIR / f"{name}.graphql"


def render_schema(schema):
    return str(schema).rstrip("\n") + "\n"


def export_schemas():
    SNAPSHOT_DIR.mkdir(exist_ok=True)
    paths = []
    for name, schema in get_schemas().items():
        path = snapshot_path(name)
        path.write_text(render_schema(schema), encoding="utf-8")
        paths.append(path)
    return paths
