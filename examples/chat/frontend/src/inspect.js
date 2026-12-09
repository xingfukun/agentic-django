const inspector = document.getElementById("run-inspector");

if (inspector) {
  const timeline = document.getElementById("inspect-events");
  const connect = document.getElementById("inspect-connect");
  const disconnect = document.getElementById("inspect-disconnect");
  const connection = document.getElementById("inspect-connection");
  let cursor = "0";
  let stream;

  async function loadDetail() {
    const response = await fetch(inspector.dataset.detail);
    if (!response.ok) throw new Error(`Run detail returned ${response.status}`);
    const detail = await response.json();
    document.getElementById("inspect-status").textContent = detail.status;
    document.getElementById("inspect-error").textContent = detail.error?.trim().split("\n").at(-1) || "None";
    document.getElementById("inspect-usage").textContent = detail.usage
      ? `${detail.usage.requests} requests · ${detail.usage.total_tokens} tokens`
      : "Unavailable";
  }

  function refreshDetail() {
    void loadDetail().catch((error) => {
      document.getElementById("inspect-error").textContent = error.message;
    });
  }

  function stop(label) {
    stream.close();
    connection.textContent = label;
    connect.disabled = false;
    disconnect.disabled = true;
  }

  function start() {
    // 手动重连按运行游标恢复；连接意外断开时由 EventSource 发送 Last-Event-ID。
    const url = new URL(inspector.dataset.stream, window.location.href);
    url.searchParams.set("after", cursor);
    stream = new EventSource(url);
    connect.disabled = true;
    disconnect.disabled = false;
    connection.textContent = "Connecting";
    stream.onopen = () => { connection.textContent = "Connected"; };
    stream.onerror = () => {
      if (stream.readyState === EventSource.CLOSED) stop("Closed");
      else connection.textContent = "Reconnecting";
    };
    for (const kind of [
      "run_status_changed", "agent_updated_stream_event", "handoff_requested",
      "handoff_occured", "tool_called", "tool_output",
      "custom_data", "message_output_created", "text_delta_batch", "run_gap",
    ]) {
      stream.addEventListener(kind, (event) => {
        if (Number(event.lastEventId) <= Number(cursor)) return;
        cursor = event.lastEventId;
        if (kind === "text_delta_batch") return;
        const { payload } = JSON.parse(event.data);
        const item = document.createElement("li");
        item.dataset.sequence = cursor;
        const detail = payload.status || payload.agent?.name || payload.item?.raw_item?.name || payload.name;
        item.textContent = `#${cursor} ${kind}${detail ? ` · ${detail}` : ""}`;
        timeline.append(item);
        if (kind === "run_status_changed") refreshDetail();
      });
    }
    stream.addEventListener("run_end", () => {
      stop("Run ended");
      refreshDetail();
    });
  }

  connect.addEventListener("click", start);
  disconnect.addEventListener("click", () => stop("Disconnected"));
  refreshDetail();
  start();
}
