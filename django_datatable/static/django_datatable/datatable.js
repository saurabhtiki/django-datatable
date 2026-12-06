/* Pop-ups for the server-side table (templates/django_datatable/).
   The panel uses position: fixed so the table's sideways scroll box can't cut it off.
   Loaded before Alpine starts (both deferred, this one first). */
/* Small helpers: the browser may block storage (private window), so never let it break the page. */
const dtRead = (key, fallback) => {
  try {
    return JSON.parse(localStorage.getItem(key)) ?? fallback;
  } catch (error) {
    return fallback;
  }
};
const dtWrite = (key, value) => {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch (error) {
    /* not remembered, still works for this page */
  }
};

/* Row height is set on <html> at once (before the table is drawn), so there is no flicker. */
const DT_LEVELS = ["compact", "normal", "roomy"];
const dtLevel = () => {
  const saved = dtRead("dt-density", "normal");
  return DT_LEVELS.includes(saved) ? saved : "normal";
};
document.documentElement.dataset.dtDensity = dtLevel();
document.documentElement.dataset.dtBorder = dtRead("dt-border", false) === true ? "on" : "off";

document.addEventListener("alpine:init", () => {
  Alpine.data("dtDensity", () => ({
    level: dtLevel(),
    set(level) {
      this.level = level;
      document.documentElement.dataset.dtDensity = level;
      dtWrite("dt-density", level);
    },
  }));

  Alpine.data("dtBorder", () => ({
    on: dtRead("dt-border", false) === true,
    toggle() {
      this.on = !this.on;
      document.documentElement.dataset.dtBorder = this.on ? "on" : "off";
      dtWrite("dt-border", this.on);
    },
  }));

  // "Columns" menu. Hidden column names are remembered per table; the toolbar is redrawn with
  // the table on every click, so init() hides them again each time.
  Alpine.data("dtColumns", (tableId) => ({
    open: false,
    hidden: [],
    init() {
      this.hidden = dtRead(`dt-cols:${tableId}`, []);
      this.apply();
    },
    toggle(name) {
      this.hidden = this.hidden.includes(name)
        ? this.hidden.filter((item) => item !== name)
        : [...this.hidden, name];
      dtWrite(`dt-cols:${tableId}`, this.hidden);
      this.apply();
    },
    showAll() {
      this.hidden = [];
      dtWrite(`dt-cols:${tableId}`, []);
      this.apply();
    },
    apply() {
      const table = document.querySelector(`#${CSS.escape(tableId)} table`);
      if (!table) return;
      const heads = [...table.querySelectorAll("thead th")];
      heads.forEach((head, index) => {
        const name = head.dataset.dtCol;
        if (!name) return; // e.g. the Actions column: always shown
        const hide = this.hidden.includes(name);
        table.querySelectorAll("tr").forEach((row) => {
          const cell = row.children[index];
          // Skip the "Nothing matches" row, whose one cell spans every column.
          if (cell && row.children.length === heads.length) cell.hidden = hide;
        });
      });
    },
  }));

  // Column width: drag the handle on a column name's right edge. Widths are remembered per
  // table; the header is redrawn with the table on every click, so init() sets them again.
  Alpine.data("dtResize", (tableId, name) => ({
    init() {
      const width = dtRead(`dt-widths:${tableId}`, {})[name];
      if (typeof width === "number") this.set(width);
    },
    head() {
      return this.$el.closest("th");
    },
    set(width) {
      const size = width ? `${width}px` : "";
      this.head().style.width = size;
      this.head().style.minWidth = size;
    },
    save(width) {
      const widths = dtRead(`dt-widths:${tableId}`, {});
      if (width) widths[name] = width;
      else delete widths[name];
      dtWrite(`dt-widths:${tableId}`, widths);
    },
    start(event) {
      if (event.button !== 0) return;
      event.preventDefault(); // no text selection while dragging
      const handle = this.$el;
      const from = event.clientX;
      const size = this.head().getBoundingClientRect().width;
      let width = Math.round(size);
      const move = (e) => {
        width = Math.max(48, Math.round(size + e.clientX - from));
        this.set(width);
      };
      const stop = () => {
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("pointerup", stop);
        handle.removeEventListener("pointercancel", stop);
        handle.classList.remove("is-dragging");
        if (width !== Math.round(size)) this.save(width);
      };
      handle.setPointerCapture(event.pointerId);
      handle.classList.add("is-dragging");
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", stop);
      handle.addEventListener("pointercancel", stop);
    },
    reset() {
      this.set(null);
      this.save(null);
    },
  }));

  // A pop-up panel under its button; `wide` is its width in pixels on a big screen.
  Alpine.data("dtPopup", (wide = 288) => ({
    open: false,
    style: {},
    toggle() {
      if (this.open) return this.close();
      this.place();
      this.open = true;
      this.$nextTick(() => this.$refs.panel.querySelector("input:not([type=hidden])")?.focus());
    },
    close() {
      this.open = false;
    },
    place() {
      const box = this.$refs.button.getBoundingClientRect();
      const screen = window.innerWidth;
      const phone = screen < 640;
      const width = phone ? screen - 32 : Math.min(wide, screen - 32);
      const left = phone ? 16 : Math.max(16, Math.min(box.left, screen - width - 16));
      let top = box.bottom + 6;
      // Little room below the button (short screen): move the pop-up up so it stays on screen.
      if (window.innerHeight - top < 320) top = Math.max(16, window.innerHeight - 16 - 400);
      const height = window.innerHeight - top - 16;
      // An object (not a string) so Alpine merges it with x-show's display: none.
      this.style = { top: `${top}px`, left: `${left}px`, width: `${width}px`, maxHeight: `${height}px` };
    },
  }));

  // A list of rules "column, test, value", shared by the advanced filter and the highlights.
  // The settings (columns, tests, rules in use) come from a JSON <script> the server writes
  // next to the pop-up. `look` is what a new rule starts with besides its condition.
  // `starter`: show one empty rule when there are none (the highlights start empty instead, so a
  // rule pre-filled with a choice value is never sent when the user only wanted bars).
  const dtRuleList = (config, look = {}, starter = true) => {
    let nextId = 0;
    return {
      fields: config.fields,
      ops: config.ops,
      rules: [],
      init() {
        this.rules = config.rules.map((rule) => ({ ...rule, id: nextId++ }));
        if (starter && !this.rules.length) this.add();
      },
      field(rule) {
        return this.fields.find((item) => item.name === rule.field) || this.fields[0];
      },
      opsFor(rule) {
        return this.ops[this.field(rule).type];
      },
      needsValue(rule) {
        return rule.op !== "blank" && rule.op !== "nblank";
      },
      inputType(rule) {
        return { number: "number", date: "date" }[this.field(rule).type] || "text";
      },
      // A new column: keep the test if that column has it, and start the value afresh.
      reset(rule) {
        const ops = this.opsFor(rule).map((pair) => pair[0]);
        if (!ops.includes(rule.op)) rule.op = ops[0];
        rule.value = this.field(rule).options[0]?.[0] ?? "";
        rule.value2 = "";
      },
      add() {
        const rule = { id: nextId++, field: this.fields[0].name, op: "", value: "", value2: "", ...look };
        this.reset(rule);
        this.rules.push(rule);
      },
      remove(index) {
        this.rules.splice(index, 1);
        if (starter && !this.rules.length) this.add();
      },
      // Finished rules only; half-filled ones are left out.
      finished() {
        return this.rules.filter((rule) => !this.needsValue(rule) || (rule.value !== "" && (rule.op !== "between" || rule.value2 !== "")));
      },
      // A rule's condition as text, e.g. "qty:gt:10" or "qty:between:5:9".
      condition(rule) {
        const parts = [rule.field, rule.op];
        if (this.needsValue(rule)) parts.push(rule.value);
        if (rule.op === "between") parts.push(rule.value2);
        return parts.join(":");
      },
    };
  };
  const dtConfig = (configId) => JSON.parse(document.getElementById(configId).textContent);

  // Advanced filter: each finished rule becomes one hidden "af" value.
  Alpine.data("dtBuilder", (configId) => {
    const config = dtConfig(configId);
    return {
      ...dtRuleList(config),
      join: config.join,
      encoded() {
        return this.finished().map((rule) => this.condition(rule));
      },
    };
  });

  // Highlights: each finished rule becomes one hidden "hl" value, colour:style:target:condition
  // (e.g. "red:fill:row:kind:eq:metal"), and each column with bars one "green:bar:qty".
  Alpine.data("dtHighlight", (configId) => {
    const config = dtConfig(configId);
    return {
      ...dtRuleList(config, { colour: config.colours[0][0], style: "fill", target: "row" }, false),
      max: config.max,
      colours: config.colours,
      numbers: config.numbers,
      bars: config.bars,
      encoded() {
        const rules = this.finished().map((rule) => `${rule.colour}:${rule.style}:${rule.target}:${this.condition(rule)}`);
        const bars = Object.entries(this.bars).filter(([, colour]) => colour).map(([name, colour]) => `${colour}:bar:${name}`);
        return [...rules.slice(0, this.max), ...bars];
      },
    };
  });

  Alpine.data("dtChoice", () => ({
    search: "",
    matches(label) {
      return label.toLowerCase().includes(this.search.trim().toLowerCase());
    },
    // Ticks or unticks only the values still shown after "Find a value".
    setAll(on) {
      this.$root.querySelectorAll("label[data-label]").forEach((row) => {
        if (this.matches(row.dataset.label)) row.querySelector("input").checked = on;
      });
    },
  }));
});
