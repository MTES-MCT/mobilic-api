from unittest import TestCase

from app.helpers.graphql_schema_snapshot import (
    get_schemas,
    render_schema,
    snapshot_path,
)


class TestGraphQLSchemaSnapshot(TestCase):
    maxDiff = None

    def test_schemas_match_snapshots(self):
        for name, schema in get_schemas().items():
            with self.subTest(schema=name):
                path = snapshot_path(name)
                self.assertTrue(
                    path.exists(),
                    f"Missing {path.name}: run `flask export_graphql_schemas`",
                )
                self.assertEqual(
                    path.read_text(encoding="utf-8"),
                    render_schema(schema),
                    f"The {name} GraphQL schema changed: run "
                    "`flask export_graphql_schemas` and commit the result",
                )
