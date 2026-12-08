# Fixture packages contain deliberately odd Python (syntax errors, merge markers, shadowing). They are data
# for the benchmark harness, never imported or collected by pytest.
collect_ignore_glob = ["fixtures/*"]
