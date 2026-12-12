from grokboard import tools


def test_schemas_are_function_calling_shaped():
    names = {s["name"] for s in tools.schemas()}
    assert {"get_time", "get_weather"} <= names
    for s in tools.schemas():
        assert s["type"] == "function" and "parameters" in s


def test_time_tool():
    out = tools.call("get_time", tz_offset_h=3)
    assert len(out["time"]) == 5 and out["time"][2] == ":"


def test_weather_tool_shape():
    out = tools.call("get_weather", city="Berlin")
    assert set(out) >= {"city", "temp_c", "condition"}


def test_device_tools_listed():
    assert "self.audio_speaker.set_volume" in tools.DEVICE_TOOLS
    assert "self.screen.set_brightness" in tools.DEVICE_TOOLS


def test_legacy_weather_requires_injected_provider():
    assert not tools.call("get_weather", city="Example")["ok"]

    def report(city):
        return {"city": city, "condition": 0, "temp_c": 8}

    assert tools.get_weather("Example", provider=report)["temp_c"] == 8
