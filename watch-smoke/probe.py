"""Build and inspect a synthetic watch-only app through Apple's official MCP."""
import itertools
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time

bridge = subprocess.Popen(
    ["xcrun", "mcpbridge"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
)
messages = queue.Queue()
identifiers = itertools.count(1)


def read():
    for line in bridge.stdout:
        try:
            messages.put(json.loads(line))
        except ValueError:
            print("Bridge output:", line.strip())
    messages.put(None)


def send(method, params=None, identifier=None):
    message = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    if identifier is not None:
        message["id"] = identifier
    bridge.stdin.write(json.dumps(message) + "\n")
    bridge.stdin.flush()


def request(method, params=None, timeout=100):
    identifier = next(identifiers)
    send(method, params, identifier)
    deadline = time.monotonic() + timeout
    while True:
        try:
            result = messages.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
            raise RuntimeError(f"{method}: reply timed out") from None
        if result is None:
            raise RuntimeError(f"{method}: bridge exited")
        if result.get("id") == identifier:
            if "error" in result:
                raise RuntimeError(f"{method}: {result['error']}")
            return result["result"]


def call(name, timeout=100, **params):
    schema = tools[name]["inputSchema"]
    accepted = schema.get("properties", {})
    args = {key: val for key, val in params.items() if key in accepted}
    missing = set(schema.get("required", [])) - args.keys()
    if missing:
        raise RuntimeError(f"{name}: missing required inputs {missing}; schema={schema}")
    print(f"Calling {name}: {args}")
    result = request("tools/call", {"name": name, "arguments": args}, timeout)
    print(f"{name}: {json.dumps(result)[:6000]}")
    if result.get("isError"):
        raise RuntimeError(f"{name}: {result.get('content')}")
    if "structuredContent" in result:
        return result["structuredContent"]
    for item in result.get("content", []):
        try:
            return json.loads(item.get("text", ""))
        except ValueError:
            continue
    raise RuntimeError(f"{name}: missing structured result")


def simctl(*args):
    return subprocess.check_output(["xcrun", "simctl", *args], text=True, timeout=120)


def device_and_destination(destinations):
    eligible = [item for item in destinations
                if item.get("platformIdentifier") == "com.apple.platform.watchsimulator"
                and item.get("isEligible") and not item.get("isGenericDevice")]
    eligible.sort(key=lambda item: not item.get("isActive"))
    catalog = json.loads(simctl("list", "devices", "available", "-j"))["devices"]
    runtimes = {item["identifier"]: item["version"]
                for item in json.loads(simctl("list", "runtimes", "-j"))["runtimes"]}
    for destination in eligible:
        title = destination["displayTitle"]
        for runtime, devices in catalog.items():
            if "watchOS" not in runtime or runtimes.get(runtime) != destination["osVersion"]:
                continue
            for device in devices:
                if title == f"{device['name']} ({destination['osVersion']})":
                    return device, title
    raise RuntimeError(f"No watch simulator matches the MCP destinations: {eligible}")

threading.Thread(target=read, daemon=True).start()
workspace = None
try:
    init = request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                "clientInfo": {"name": "watch-mcp-smoke", "version": "1.0"}})
    print("Official MCP:", init["serverInfo"])
    send("notifications/initialized")
    tools = {item["name"]: item for item in request("tools/list")["tools"]}
    print(f"Discovered {len(tools)} tools")
    project = Path("watch-smoke/WatchSmoke.xcodeproj").resolve()
    workspace = call("XcodeOpenWorkspace", path=str(project))["workspaceIdentifier"]
    ctx = {"workspaceIdentifier": workspace}
    call("XcodeSwitchScheme", schemeName="WatchSmoke", **ctx)
    destinations = call("XcodeListRunDestinations", **ctx)
    device, title = device_and_destination(destinations["destinations"])
    if destinations.get("activeDestinationDisplayTitle") != title:
        try:
            call("XcodeSwitchRunDestination", displayTitle=title, **ctx)
        except RuntimeError:
            call("XcodeSwitchRunDestination", displayTitle=device["name"], **ctx)
    udid = device["udid"]
    print(f"Booting watch simulator: {title}, {udid}")
    boot = subprocess.Popen(["xcrun", "simctl", "bootstatus", udid, "-b"])
    try:
        result = call("BuildProject", timeout=220, **ctx)
        if boot.wait(timeout=260) != 0:
            raise RuntimeError("Watch simulator boot failed")
        print("PASS: watch simulator finished booting")
    finally:
        if boot.poll() is None:
            boot.terminate()
    if "succeed" not in str(result.get("buildResult", "")).lower() and "success" not in str(result.get("buildResult", "")).lower():
        raise RuntimeError(f"Official MCP did not confirm a successful build: {result}")
    print("PASS: Apple Xcode MCP built WatchSmoke")
    screenshot = Path(os.environ["RUNNER_TEMP"]) / "watch-smoke.png"
    bundle = "org.example.watchmcpsmoke"
    session = None
    try:
        session = call("DeviceInteractionStartWorkspaceSession", sessionIdentifier="WatchSmoke",
                       timeout=120, **ctx)["interactionSessionKey"]
        call("DeviceInteractionInstallAndRun", interactionSessionKey=session, timeout=150, **ctx)
        time.sleep(5)
        view = call("DeviceInteractionSynthesize", interactSessionKey=session, activationBundleId=bundle)
        capture = view.get("screenshotPath") or view.get("thumbnailScreenshotPath")
        shutil.copyfile(capture, screenshot)
        print("Simulator screenshot captured by Apple Xcode MCP")
    except (RuntimeError, KeyError, OSError, TypeError) as error:
        print(f"MCP simulator interaction unavailable: {error}")
        products = Path.home().glob("Library/Developer/Xcode/DerivedData/WatchSmoke-*/Build/Products/Debug-watchsimulator/WatchSmoke.app")
        app = max(products, key=lambda path: path.stat().st_mtime, default=None)
        if app is None:
            raise RuntimeError("Could not locate the product built by MCP") from error
        simctl("install", udid, str(app))
        print(simctl("launch", udid, bundle))
        time.sleep(6)
        simctl("io", udid, "screenshot", str(screenshot))
        print("Simulator screenshot captured by Apple simctl after the MCP build")
    finally:
        if session:
            try:
                call("DeviceInteractionEndSession", interactionSessionKey=session, timeout=25)
            except RuntimeError as error:
                print("Device session cleanup:", error)
finally:
    if workspace:
        try:
            call("XcodeCloseWorkspace", workspaceIdentifier=workspace, timeout=20)
        except RuntimeError as error:
            print("Workspace cleanup:", error)
    bridge.terminate()
    try:
        bridge.wait(timeout=5)
    except subprocess.TimeoutExpired:
        bridge.kill()
