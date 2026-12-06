import htmx from "htmx.org";

window.htmx = htmx;

document.addEventListener("htmx:sseBeforeMessage", (event) => {
  const target = event.target;
  const message = event.detail;
  if (!target.hasAttribute("data-text-preview") && !target.hasAttribute("data-tool-preview")) return;
  // The native stream carries JSON. Put the selected contents into text nodes.
  event.preventDefault();
  const { payload } = JSON.parse(message.data);
  if (message.type === "text_delta_batch") {
    if (!target.hasAttribute("data-final-text")) {
      target.textContent += payload.deltas.map(({ delta }) => delta).join("");
    }
  } else if (message.type === "message_output_created") {
    const content = payload.item.raw_item.content;
    target.textContent = content.filter((part) => part.type === "output_text").map(({ text }) => text).join("");
  } else if (message.type === "custom_data" && payload.name === "card") {
    const card = document.createElement("section");
    const title = document.createElement("strong");
    const value = document.createElement("p");
    card.className = "card";
    title.textContent = payload.data.title;
    value.textContent = payload.data.value;
    card.append(title, value);
    target.append(card);
  } else if (message.type === "tool_called" || message.type === "tool_output") {
    const item = payload.item.raw_item;
    const label = document.createElement("p");
    label.textContent = String(item.output ?? item.name ?? "Tool");
    target.append(label);
  }
});

void import("htmx-ext-sse");
