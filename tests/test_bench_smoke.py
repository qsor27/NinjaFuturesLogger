from tests import bench_positions


def test_benchmark_runs_at_tiny_size(capsys):
    bench_positions.main(["--sizes", "60", "--repeat", "1"])
    out = capsys.readouterr().out
    assert "BENCH positions" in out
    assert "list p1 [none]" in out
    assert "simulation.run" in out
