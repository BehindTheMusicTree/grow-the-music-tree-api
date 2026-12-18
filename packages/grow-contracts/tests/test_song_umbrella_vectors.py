from the_music_tree_grow_contracts.vectors import load_song_umbrella_vectors


def _targets_umbrella(graph: dict[str, dict], node_id: str) -> bool:
    return any(node.get("parent") == node_id for node in graph.values())


def test_vectors_are_versioned_and_cases_are_unique() -> None:
    vectors = load_song_umbrella_vectors()
    ids = [case["id"] for case in vectors["cases"]]
    assert vectors["version"] == 1
    assert len(ids) == len(set(ids)) and ids


def test_steps_reference_existing_nodes_and_expect_consistent_outcomes() -> None:
    vectors = load_song_umbrella_vectors()
    for case in vectors["cases"]:
        graph = {node["id"]: dict(node) for node in vectors["graph"]["nodes"]}
        assigned = None
        for step in case["steps"]:
            if step["op"] == "addChild":
                child = step["child"]
                assert child["parent"] in graph, (case["id"], child["parent"])
                assert child["id"] not in graph, (case["id"], child["id"])
                graph[child["id"]] = child
                umbrella = _targets_umbrella(graph, child["parent"])
                expected = step["expected"]
                assert expected["umbrella"] is umbrella, (case["id"], child["parent"])
                assert expected["target"] == assigned, (case["id"], "first child must not reassign the song")
                if "toRefine" in expected:
                    refine = assigned is not None and _targets_umbrella(graph, assigned)
                    assert expected["toRefine"] is refine, (case["id"], child["parent"])
            elif step["op"] == "assign":
                target = step["target"]
                assert target in graph, (case["id"], target)
                assigned = target
                umbrella = _targets_umbrella(graph, target)
                expected = step["expected"]
                assert expected["target"] == target, (case["id"], target)
                assert expected["warning"] == ("umbrella" if umbrella else None), (case["id"], target)
                assert expected["toRefine"] is umbrella, (case["id"], target)
            else:
                raise AssertionError(f"unknown op {step['op']!r} in {case['id']}")
