"""Neo4j driver wrapper for AuthLookup GraphRAG. This is the only module that talks to Neo4j."""

from typing import Any

from src.config import get_config

try:
    from neo4j import GraphDatabase
except ImportError:
    GraphDatabase = None  # type: ignore[misc, assignment]


class GraphStore:
    """
    Neo4j driver wrapper: connect, execute parameterized Cypher, close.
    Use run_cypher() only after connect(); all Cypher must use $param syntax.
    """

    def __init__(
        self,
        uri: str | None = None,
        user: str | None = None,
        password: str | None = None,
        database: str | None = None,
    ) -> None:
        if GraphDatabase is None:
            raise ImportError("neo4j required. Install with: pip install neo4j>=5.0.0")
        config = get_config()
        neo4j_config = config.get("neo4j", {})
        self._uri = uri or neo4j_config.get("uri", "bolt://localhost:7687")
        self._user = user or neo4j_config.get("user", "neo4j")
        self._password = password or neo4j_config.get("password", "password")
        self._database = database or neo4j_config.get("database", "authlookup")
        self._driver: Any = None

    def connect(self) -> None:
        """Create the Neo4j driver and verify connectivity."""
        self._driver = GraphDatabase.driver(
            self._uri,
            auth=(self._user, self._password),
        )
        self._driver.verify_connectivity()

    def close(self) -> None:
        """Close the Neo4j driver if open."""
        if self._driver is not None:
            self._driver.close()
            self._driver = None

    def run_cypher(self, query: str, parameters: dict | None = None) -> list[dict]:
        """
        Execute a parameterized Cypher query and return records as list of dicts.
        Call connect() before first use. Use $param in query; pass parameters dict.
        """
        if self._driver is None:
            raise RuntimeError("GraphStore not connected. Call connect() first.")
        params = parameters if parameters is not None else {}
        with self._driver.session(database=self._database) as session:
            result = session.run(query, params)
            return [dict(record) for record in result]

    def __enter__(self) -> "GraphStore":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
