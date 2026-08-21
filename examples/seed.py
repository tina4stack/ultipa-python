#!/usr/bin/env python3
"""Populate an Ultipa community-edition instance with a small demo social/work graph
— people (with photos), companies, projects, skills and their relationships — so you
can try the driver and GQL queries against real data in seconds.

    python examples/seed.py ultipa://admin:PASSWORD@HOST:60061
    # graph defaults to "default"; override with TINA4_ULTIPA_GRAPH

Re-running is safe: it clears the demo labels (Person/Company/Project/Skill) first.
Photos are 64px JPEGs of AI-generated, non-existent people (thispersondoesnotexist.com),
stored as BLOB properties — a nice demo of binary round-tripping through gqldb.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from tina4_ultipa import UltipaClient  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "sample_data")
LABELS = ["Person", "Company", "Project", "Skill"]


def _load():
    with open(os.path.join(DATA, "people.json"), encoding="utf-8") as f:
        return json.load(f)


def _face(name):
    with open(os.path.join(DATA, "faces", name), "rb") as f:
        return f.read()


def main():
    url = sys.argv[1] if len(sys.argv) > 1 else os.environ.get(
        "TINA4_ULTIPA_URL", "ultipa://admin:C8e1234!@localhost:60061")
    graph = os.environ.get("TINA4_ULTIPA_GRAPH", "default")
    db = UltipaClient.from_url(url, connect_timeout=8).connect()
    db.graph = graph
    data = _load()
    print(f"Seeding demo graph into '{graph}' on {db.server_version} …")

    for lbl in LABELS:                                   # clean slate for the demo labels
        db.execute(f"MATCH (n:{lbl}) DETACH DELETE n")
    for c in data["companies"]:
        db.execute("INSERT (:Company {name: $n})", params={"n": c})
    for pr in data["projects"]:
        db.execute("INSERT (:Project {name: $n})", params={"n": pr})
    for s in data["skills"]:
        db.execute("INSERT (:Skill {name: $n})", params={"n": s})
    for p in data["people"]:                             # people carry a photo BLOB
        db.execute(
            "INSERT (:Person {name: $name, title: $title, city: $city, photo: $photo})",
            params={"name": p["name"], "title": p["title"], "city": p["city"], "photo": _face(p["face"])})

    edges = [0]

    def link(a_lbl, a, rel, b_lbl, b):
        db.execute(
            f"MATCH (a:{a_lbl} {{name: $a}}), (b:{b_lbl} {{name: $b}}) INSERT (a)-[:{rel}]->(b)",
            params={"a": a, "b": b})
        edges[0] += 1

    for p in data["people"]:
        link("Person", p["name"], "WORKS_AT", "Company", p["company"])
        for s in p["skills"]:
            link("Person", p["name"], "HAS_SKILL", "Skill", s)
        for pr in p["projects"]:
            link("Person", p["name"], "CONTRIBUTES_TO", "Project", pr)
        for k in p["knows"]:
            link("Person", p["name"], "KNOWS", "Person", k)
    for mgr, rep in data["manages"]:
        link("Person", mgr, "MANAGES", "Person", rep)

    print(f"  {len(data['people'])} people · {len(data['companies'])} companies · "
          f"{len(data['projects'])} projects · {len(data['skills'])} skills · {edges[0]} relationships")
    print("Done. Try:  MATCH (n:Person)-[e]->(m) RETURN n, e, m LIMIT 100")
    db.close()


if __name__ == "__main__":
    main()
