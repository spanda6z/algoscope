from algoscope.risk import assess_asset


def test_active_authorities_are_flagged():
    report = {
        "manager": "ADDR",
        "freeze": "ADDR",
        "clawback": "None / renounced",
        "top_holder_concentration_page": 65.0,
        "holder_page_count": 10,
        "holder_page_limit": 1000,
    }
    flags = assess_asset(report)
    assert any("Manager" in flag for flag in flags)
    assert any("Freeze" in flag for flag in flags)
    assert any("50%" in flag for flag in flags)
