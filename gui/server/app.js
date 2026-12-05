/* GUI de Forge Neo. Sin dependencias: DOM a mano y fetch a la API local.
   Todo el texto que llega del servidor se inserta con textContent, nunca con
   innerHTML: la salida de docker puede contener cualquier cosa. */

(() => {
  "use strict";

  const TOKEN = document.documentElement.dataset.token;
  const state = {
    view: "status", snap: null, task: null, lines: 0, logLines: 0, logKey: "",
    cancelled: false, mode: "idle",
  };
  const $ = (sel, root = document) => root.querySelector(sel);

  // ---------------------------------------------------------------- utilidades

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child.nodeType ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  async function api(path, options = {}) {
    const init = { method: options.method || "GET", headers: {} };
    if (init.method !== "GET") {
      init.headers["Content-Type"] = "application/json";
      init.headers["X-Token"] = TOKEN;
      init.body = JSON.stringify(options.body || {});
    }
    const res = await fetch(path, init);
    let data = {};
    try { data = await res.json(); } catch { /* respuesta sin cuerpo */ }
    if (!res.ok) throw new Error(data.error || `Error ${res.status}`);
    return data;
  }

  function toast(message, kind = "") {
    let host = $(".toasts");
    if (!host) { host = el("div", { class: "toasts" }); document.body.append(host); }
    const node = el("div", { class: `toast ${kind}`, text: message });
    host.append(node);
    setTimeout(() => node.remove(), 4200);
  }

  function copy(text) {
    navigator.clipboard.writeText(text).then(
      () => toast("Copiado al portapapeles"),
      () => toast("No se pudo copiar", "err"),
    );
  }

  const codeBlock = (text) =>
    el("div", { class: "code" },
      el("code", { text }),
      el("button", { class: "copy", title: "Copiar", text: "copiar", onclick: () => copy(text) }));

  const dot = (kind) => el("span", { class: `gauge-dot dot-${kind}` });

  // ---------------------------------------------------------------- estado

  async function poll() {
    try {
      const data = await api("/api/state");
      state.snap = data;
      renderInstrument(data);
      renderViewContent(data);
      updateDownloadBars(data);
      updateTaskUi(data);
      updateConsoleMode(data);
    } catch (err) {
      console.warn(err);
    }
  }

  // La consola enseña una cosa a la vez: lo que está haciendo la GUI o, cuando
  // ya no hay nada en marcha, el log del servicio. Al terminar una tarea no se
  // cambia de fuente en el acto: se deja leer el final y el siguiente sondeo lo
  // pasa al log si el contenedor está arriba.
  function updateConsoleMode(snap) {
    if (state.task) return;
    if (!snap.container.running) {
      stopLogs();
      return;
    }
    // Si la consola viene de una tarea, su salida se queda y el log se
    // encadena debajo: al arrancar se ve el make y lo que dice Forge después.
    if (state.mode !== "logs") watchLogs({ chain: $("#console").childElementCount > 0 });
  }

  // Reconstruir la vista en cada refresco borraría lo que el usuario está
  // escribiendo. Se repinta solo cuando cambia algo que la vista muestra.
  function signature(snap) {
    return JSON.stringify({
      req: snap.requirements.map((r) => [r.key, r.ok]),
      running: snap.container.running,
      exists: snap.container.exists,
      image: snap.image.exists,
      rebuild: snap.image.rebuild,
      advice: snap.image.advice,
      remote: snap.remote && snap.remote.advice,
      canUpdate: snap.remote && snap.remote.can_update,
      sage: snap.image.sage,
      env: snap.env.exists,
      seeded: snap.seeded_extensions.length,
      runtime: snap.gpu.nvidia_runtime,
      models: (snap.models || []).map((m) => [m.count, (m.downloads || []).map((d) => d.present)]),
      downloads: Object.values(snap.downloads || {}).map((d) => [d.id, d.status]),
    });
  }

  function renderInstrument(snap) {
    const host = $("#instrument");
    host.replaceChildren(
      gauge(snap.gpu.available ? "ok" : "err", "GPU",
        snap.gpu.available ? `${snap.gpu.name} · ${snap.gpu.vram_mb} MB` : "no detectada"),
      gauge(dockerKind(snap), "Docker", dockerText(snap)),
      gauge(snap.container.running ? "ok" : snap.container.exists ? "warn" : "idle", "Servicio",
        snap.container.running ? "en marcha" : snap.container.exists ? "parado" : "sin contenedor"),
      gauge(snap.image.exists ? "ok" : "idle", "Imagen",
        snap.image.exists ? snap.image.size || "construida" : "no construida"),
    );
    $("#repo-name").textContent = snap.repo;
  }

  function gauge(kind, key, value) {
    return el("div", { class: "gauge" },
      dot(kind),
      el("span", { class: "gauge-key", text: key }),
      el("span", { class: "gauge-val", text: value, title: value }));
  }

  const dockerKind = (snap) =>
    !snap.docker.installed || snap.docker.permission_denied || !snap.docker.daemon ? "err" : "ok";
  const dockerText = (snap) => {
    if (!snap.docker.installed) return "no instalado";
    if (snap.docker.permission_denied) return "sin permiso";
    if (!snap.docker.daemon) return "daemon parado";
    return snap.docker.version || "listo";
  };

  // ---------------------------------------------------------------- navegación

  function go(view) {
    state.view = view;
    state.forceRender = true;
    document.querySelectorAll(".nav-item").forEach((button) => {
      button.toggleAttribute("aria-current", button.dataset.view === view);
      if (button.dataset.view === view) button.setAttribute("aria-current", "page");
    });
    renderViewContent(state.snap);
  }

  function renderViewContent(snap) {
    if (!snap) return;
    const sig = signature(snap);
    // `force` lo usan navegación y acciones; los sondeos periódicos no repintan
    // si nada ha cambiado (protege los formularios a medio rellenar).
    if (sig === state.sig && !state.forceRender) return;
    state.sig = sig;
    state.forceRender = false;
    const host = $("#content");
    const builders = {
      status: viewStatus, launch: viewLaunch, install: viewInstall, uninstall: viewUninstall,
    };
    host.replaceChildren(builders[state.view](snap));
  }

  // ---------------------------------------------------------------- vista: estado

  function viewStatus(snap) {
    const blockers = snap.blockers || [];
    const blocked = blockers.length > 0;

    const hero = el("div", { class: "stack" },
      el("p", { class: "eyebrow", text: "Estado" }),
      el("h1", { class: "hero", text: "Forge Neo" }),
      el("p", {
        text: blocked
          ? `Faltan ${blockers.length} requisito${blockers.length === 1 ? "" : "s"} para arrancar. Cada uno lleva su comando.`
          : snap.container.running
            ? "El servicio está en marcha. La WebUI te espera en el navegador."
            : snap.image.exists
              ? "Todo listo: imagen construida y GPU respondiendo."
              : "Requisitos cubiertos. Falta construir la imagen (20-30 min la primera vez).",
      }));

    const wrappers = [];

    if (snap.container.running) {
      wrappers.push(el("div", { class: "banner banner-info" },
        el("h3", { text: "El servicio está en marcha" }),
        el("p", { class: "small", text: `${snap.webui} · imagen ${snap.container.image || "desconocida"}` }),
        el("div", { class: "row", style: "margin-top:10px" },
          el("a", { class: "btn btn-accent", href: snap.webui, target: "_blank", rel: "noopener", text: "Abrir la WebUI" }),
          actionButton("Parar", () => post("/api/stop"), "btn-ghost"),
          actionButton("Reiniciar", () => post("/api/restart"), "btn-ghost"))));
    }

    if (snap.docker.permission_denied) {
      wrappers.push(el("div", { class: "banner banner-err" },
        el("h3", { text: "No tienes permiso para hablar con Docker" }),
        el("p", { class: "small", text: "Tu usuario tiene que estar en el grupo 'docker', y para que aplique hay que cerrar sesión y volver a entrar. Después, esta app funcionará sin pedirte nada." }),
        codeBlock("sudo usermod -aG docker $USER")));
    }

    const requirements = el("section", { class: "stack-lg" },
      el("div", { class: "stack" },
        el("p", { class: "eyebrow", text: "Requisitos" }),
        ...snap.requirements.flatMap(requirementRow)));

    let next;
    if (blocked) {
      next = el("div", { class: "card stack" },
        el("h2", { class: "section", text: "Resuelve primero los requisitos en rojo" }),
        el("p", { class: "small", text: "Los comandos de arriba son los únicos que necesitan permisos de administrador. Ejecútalos en una terminal y vuelve a comprobar." }),
        refreshButton());
    } else if (snap.container.running) {
      next = el("div", { class: "card stack" },
        el("h2", { class: "section", text: "Está en marcha" }),
        el("p", { class: "small", text: "Puedes pararlo para liberar la GPU o reiniciarlo si cambiaste el .env." }),
        el("div", { class: "row wrap" },
          actionButton("Parar", () => post("/api/stop"), "btn-ghost"),
          actionButton("Reiniciar", () => post("/api/restart"), "btn-ghost")));
    } else {
      next = el("div", { class: "card stack" },
        el("h2", { class: "section", text: snap.image.exists ? "Listo para arrancar" : "Listo para instalar" }),
        el("p", { class: "small", text: snap.image.exists
          ? "El asistente pregunta qué vas a generar y elige el perfil de memoria y la atención."
          : "La imagen aún no está construida. El asistente te lleva paso a paso." }),
        el("div", { class: "row wrap" },
          el("button", { class: "btn btn-accent", text: snap.image.exists ? "Elegir cómo arrancar" : "Ir a la instalación", onclick: () => go(snap.image.exists ? "launch" : "install") }),
          refreshButton()));
    }

    const nextSection = el("section", { class: "stack" },
      el("p", { class: "eyebrow", text: "Siguiente paso" }), next);

    return el("div", { class: "stack-lg" }, hero, ...wrappers, requirements, nextSection);
  }

  function requirementRow(req) {
    if (req.ok) {
      return [el("div", { class: "row row-top" }, dot("ok"),
        el("div", { class: "stack", style: "gap:2px;flex:1" },
          el("h3", { class: "sub", text: req.title }),
          el("p", { class: "small", text: req.why })),
        el("span", { class: "pill pill-ok", text: "OK" }))];
    }
    const kind = req.level === "blocking" ? "err" : req.level === "degraded" ? "warn" : "info";
    const label = req.level === "blocking" ? "BLOQUEA" : req.level === "degraded" ? "AVISO" : "INFO";
    const extra = [];
    if (req.fix) {
      // Un `fix` con saltos de línea es una receta de varios comandos: se
      // muestra como bloque para poder copiarla de una vez.
      const isCommand = req.fix.includes("\n") || /^(sudo|make|docker|nvidia-smi|python3)\b/.test(req.fix);
      extra.push(isCommand
        ? codeBlock(req.fix)
        : el("p", { class: "small", text: req.fix }));
    }
    if (req.docs) {
      extra.push(el("a", { class: "link small", href: req.docs, target: "_blank", rel: "noopener", text: "Documentación oficial" }));
    }
    return [
      el("div", { class: "row row-top" }, dot(kind),
        el("div", { class: "stack", style: "gap:2px;flex:1" },
          el("h3", { class: "sub", text: req.title }),
          el("p", { class: "small", text: req.why })),
        el("span", { class: `pill pill-${kind}`, text: label })),
      el("div", { class: "stack", style: "margin-left:20px;gap:7px" }, ...extra),
    ];
  }

  // ---------------------------------------------------------------- vista: arrancar

  function viewLaunch(snap) {
    const tabs = el("div", { class: "row wrap", style: "gap:6px" });
    const body = el("div");
    const nodes = { presets: launchPresets, wizard: launchWizard, advanced: launchAdvanced };

    tabs.replaceChildren(
      tabButton("Presets", "presets"),
      tabButton("Asistente", "wizard"),
      tabButton("Avanzado", "advanced"),
    );

    const select = (name) => {
      state.launchTab = name;
      tabs.querySelectorAll("button").forEach((b) => {
        if (b.dataset.tab === name) b.setAttribute("aria-pressed", "true");
        else b.removeAttribute("aria-pressed");
      });
      body.replaceChildren(nodes[name](snap));
    };

    tabs.querySelectorAll("button").forEach((b) =>
      b.addEventListener("click", () => select(b.dataset.tab)));

    const initial = state.launchTab || "presets";
    const wrapper = el("div", { class: "stack-lg" }, header("Arrancar", "Tres formas de llegar al mismo sitio, de menos a más control."), tabs, body);
    // Se pinta después de montar el árbol para que los nodos existan.
    queueMicrotask(() => select(initial));
    return wrapper;
  }

  function tabButton(label, name) {
    return el("button", { class: "btn btn-ghost btn-sm", "data-tab": name, text: label });
  }

  function launchPresets(snap) {
    let selected = snap.catalog.presets[0]?.target;
    const buttons = snap.catalog.presets.map((preset) => {
      const button = el("button", { class: "preset", "aria-pressed": preset.target === selected ? "true" : "false" },
        el("div", { class: "preset-top" },
          el("span", { class: "preset-title", text: preset.title }),
          el("span", { class: "spacer" }),
          el("span", { class: "pill pill-dim", text: preset.target })),
        el("span", { class: "preset-sub", text: preset.subtitle }),
        el("p", { class: "small", text: preset.when }),
        el("p", { class: "mono faint", text: `make ${preset.target}  →  ${Object.entries(preset.defaults).map(([k, v]) => `${k} ${v}`).join("  ·  ")}` }),
        preset.warning ? el("div", { class: "banner banner-warn" }, el("h3", { text: "Ten en cuenta" }), el("p", { class: "small", text: preset.warning })) : null);
      button.addEventListener("click", () => {
        selected = preset.target;
        buttons.forEach((b) => b.setAttribute("aria-pressed", b === button ? "true" : "false"));
      });
      return button;
    });

    return el("div", { class: "stack" },
      el("div", { class: "presets" }, ...buttons),
      actionButton("Arrancar con este preset", () => {
        post("/api/start", { preset: selected });
      }, "btn-accent", !snap.ready));
  }

  function launchWizard(snap) {
    const presets = snap.catalog.presets;
    const modelSelect = el("select", {}, ...presets.map((p) => el("option", { value: p.target, text: p.title })));
    const kindSelect = el("select", {}, el("option", { value: "imagen", text: "Imagen" }), el("option", { value: "video", text: "Vídeo" }));
    const resInput = el("input", { type: "number", value: "1024", min: "512", max: "2048", step: "64" });
    const refsToggle = el("input", { type: "checkbox" });
    const apiToggle = el("input", { type: "checkbox" });
    const summary = el("div", { class: "card stack" });

    function answer() {
      const preset = presets.find((p) => p.target === modelSelect.value) || presets[0];
      const isVideo = kindSelect.value === "video" || preset.target === "wan";
      const resolution = Number(resInput.value) || 1024;
      const refs = refsToggle.checked;
      let attn, reason;
      if (isVideo) { attn = "ck"; reason = "vídeo: ~32k tokens, la atención domina"; }
      else if (preset.target === "krea2" && refs) { attn = "ck"; reason = "Krea 2 con referencias: CK rinde (25,6 → 18,6 s a 1280 px)"; }
      else if (resolution >= 1280) { attn = "ck"; reason = `imagen a ${resolution} px: CK INT8 rinde más`; }
      else { attn = "flash"; reason = "secuencias cortas: CK no aporta y el offload domina"; }
      const te = preset.target === "krea2" && refs ? "gpu" : "";
      return { preset, attn, te, reason };
    }

    function paint() {
      const { attn, te, reason } = answer();
      const vars = {};
      if (attn !== "flash") vars.ATTN = attn;
      if (te) vars.TE = te;
      const command = ["make", modelSelect.value, ...Object.entries(vars).map(([k, v]) => `${k}=${v}`),
        apiToggle.checked ? "WARMUP=1" : ""].filter(Boolean).join(" ");
      summary.replaceChildren(
        el("h2", { class: "section", text: "Lo que se va a lanzar" }),
        listRow("Atención", `${attn} — ${reason}`),
        listRow("Memoria", "auto — nvidia-smi decide el perfil"),
        listRow("Text encoder", te ? `${te} — en GPU por las referencias` : "auto — Forge decide"),
        listRow("Warmup", apiToggle.checked ? "sí, torch.compile al arrancar" : "no"),
        el("p", { class: "mono", text: command }));
    }

    [modelSelect, kindSelect, resInput, refsToggle, apiToggle].forEach((control) =>
      control.addEventListener("change", paint));
    paint();

    const field = (label, hint, control) =>
      el("label", { class: "field" }, el("span", {}, label, hint ? el("span", { class: "hint", text: ` · ${hint}` }) : null), control);

    return el("div", { class: "stack" },
      el("div", { class: "card stack" },
        field("Modelo", "el checkpoint que tienes pensado usar", modelSelect),
        field("Qué generas", "el vídeo usa secuencias mucho más largas", kindSelect),
        field("Lado mayor (px)", "a partir de 1280 px la atención INT8 rinde más", resInput),
        el("label", { class: "switch" }, refsToggle, el("span", { class: "track" }),
          el("span", {}, "Mando imágenes de referencia (Moodboard / Identity Edit)")),
        el("label", { class: "switch" }, apiToggle, el("span", { class: "track" }),
          el("span", {}, "Lotes repetidos por API: añadir warmup")),
        el("p", { class: "small", text: "Las respuestas solo afectan a este arranque; no se guarda nada." })),
      summary,
      actionButton("Arrancar con lo recomendado", () => {
        const { preset, attn, te } = answer();
        const vars = {};
        if (attn !== "flash") vars.ATTN = attn;
        if (te) vars.TE = te;
        if (apiToggle.checked) vars.WARMUP = "1";
        post("/api/start", { preset: preset.target, vars });
      }, "btn-accent", !snap.ready));
  }

  const listRow = (key, value) =>
    el("div", { class: "row" },
      el("span", { class: "gauge-key", style: "width:110px", text: key }),
      el("span", { class: "small dim", text: value }));

  function launchAdvanced(snap) {
    const fields = [];
    const values = {};

    snap.catalog.axes.forEach((axis) => {
      const select = el("select", {}, ...axis.options.map((option) =>
        el("option", {
          value: option.value,
          // Se antepone el valor para que el desplegable diga "flash — ..." y no
          // solo la moraleja: al cerrarlo hay que ver qué está elegido.
          text: `${option.value} — ${option.label}`,
          selected: option.value === axis.default ? true : null,
        })));
      values[axis.key] = select;
      fields.push(el("label", { class: "field" },
        el("span", {}, axis.title, el("span", { class: "hint", text: ` · ${axis.help}` })), select));
    });

    const sageNote = el("div");
    function paintSage() {
      const attn = values.ATTN ? values.ATTN.value : "";
      const wants = attn === "sage" || attn === "sage-triton";
      sageNote.replaceChildren();
      sageNote.hidden = !wants;
      if (!wants) return;
      sageNote.append(snap.image.sage
        ? el("div", { class: "banner banner-info" },
          el("h3", { text: "Usará forge-neo:sage" }),
          el("p", { class: "small", text: "SageAttention ya está horneado. El arranque elige esa imagen solo." }))
        : el("div", { class: "banner banner-warn" },
          el("h3", { text: "Falta la imagen :sage" }),
          el("p", { class: "small", text: "SageAttention se instala en el build, no al arrancar. Constrúyela en Instalar, paso Imagen." })));
    }
    if (values.ATTN) values.ATTN.addEventListener("change", paintSage);
    paintSage();

    const saved = (snap.env.values.EXTRA_ARGS || "").trim().split(/\s+/).filter(Boolean);
    const savedSet = new Set(saved);
    const hasSaved = saved.length > 0;
    const exclusive = snap.catalog.exclusive || { vram: [], unet: [] };
    const known = new Set(snap.catalog.flags.map((flag) => flag.flag));

    function savedChecked(flag) {
      const group = exclusive.vram.includes(flag) ? exclusive.vram
        : exclusive.unet.includes(flag) ? exclusive.unet : null;
      if (!group) return savedSet.has(flag);
      const present = group.filter((item) => savedSet.has(item));
      return present.length ? present[present.length - 1] === flag : false;
    }

    function valueAfter(flag) {
      const index = saved.indexOf(flag);
      return index >= 0 && index + 1 < saved.length ? saved[index + 1] : "";
    }

    const flagControls = {};
    const groups = {};
    snap.catalog.flags.forEach((flag) => {
      (groups[flag.group] = groups[flag.group] || []).push(flag);
    });

    const flagSections = Object.entries(groups).map(([group, flags]) =>
      el("div", { class: "card stack" },
        el("h2", { class: "section", text: group }),
        ...flags.map((flag) => {
          let control;
          if (flag.kind === "switch") {
            const on = hasSaved ? savedChecked(flag.flag) : flag.default_on;
            control = el("input", { type: "checkbox", checked: on ? true : null });
            flagControls[flag.flag] = control;
            control.addEventListener("change", () => {
              if (!control.checked) return;
              const groupFlags = exclusive.vram.includes(flag.flag) ? exclusive.vram
                : exclusive.unet.includes(flag.flag) ? exclusive.unet : null;
              if (!groupFlags) return;
              groupFlags.forEach((other) => {
                if (other !== flag.flag && flagControls[other]) flagControls[other].checked = false;
              });
            });
            return el("div", { class: "stack", style: "gap:2px" },
              el("label", { class: "switch" }, control, el("span", { class: "track" }),
                el("span", { class: "sub", text: flag.title })),
              el("p", { class: "small", style: "margin-left:48px", text: flag.help }));
          }
          if (flag.kind === "choice") {
            const current = valueAfter(flag.flag);
            control = el("select", {},
              el("option", { value: "", text: "no fijar" }),
              ...flag.choices.map((choice) => el("option", {
                value: choice,
                text: choice,
                selected: choice === current ? true : null,
              })));
          } else {
            control = el("input", {
              type: "text",
              placeholder: flag.value_help || "",
              value: valueAfter(flag.flag),
            });
          }
          flagControls[flag.flag] = control;
          return el("label", { class: "field" }, el("span", {}, flag.title), control,
            el("span", { class: "small dim", text: flag.help }));
        })));

    const extra = el("input", { type: "text", class: "mono", placeholder: "flags que no estén en la lista" });
    extra.value = saved.filter((token, index) => {
      if (known.has(token)) return false;
      if (index > 0 && known.has(saved[index - 1])) {
        const spec = snap.catalog.flags.find((flag) => flag.flag === saved[index - 1]);
        if (spec && spec.kind !== "switch") return false;
      }
      return true;
    }).join(" ");

    function compose() {
      const out = [];
      const vram = [];
      const unet = [];
      snap.catalog.flags.forEach((flag) => {
        const control = flagControls[flag.flag];
        if (!control) return;
        if (flag.kind === "switch") {
          if (!control.checked) return;
          if (exclusive.vram.includes(flag.flag)) vram.push(flag.flag);
          else if (exclusive.unet.includes(flag.flag)) unet.push(flag.flag);
          else out.push(flag.flag);
          return;
        }
        const value = control.value.trim();
        if (!value) return;
        out.push(flag.flag, value);
      });
      if (vram.length) out.push(vram[vram.length - 1]);
      if (unet.length) out.push(unet[unet.length - 1]);
      extra.value.trim().split(/\s+/).filter(Boolean).forEach((token) => {
        if (!known.has(token) && !out.includes(token)) out.push(token);
      });
      return out;
    }

    return el("div", { class: "stack" },
      el("div", { class: "card stack" },
        el("h2", { class: "section", text: "Ejes del arranque" }),
        el("p", { class: "small", text: "Los mismos valores que aceptan los presets. 'auto' deja que el Makefile decida." }),
        ...fields,
        sageNote),
      ...flagSections,
      el("div", { class: "card stack" },
        el("h2", { class: "section", text: "Argumentos libres" }),
        el("p", { class: "small", text: "Se añaden tal cual. Útil para flags que no estén en la lista; no se valida lo que escribas." }),
        extra),
      el("div", { class: "banner banner-info" },
        el("h3", { text: "Dos formas de arrancar, y no se mezclan" }),
        el("p", { class: "small", text: "Con los ejes en su valor por defecto se guarda EXTRA_ARGS y se usa make up: el .env sí se aplica. Si cambias un eje, el Makefile construye su perfil y sustituye EXTRA_ARGS; los interruptores de esta pantalla no entran en ese arranque." })),
      el("div", { class: "row wrap" },
        actionButton("Guardar en .env", async () => {
          await post("/api/env", { changes: { EXTRA_ARGS: compose().join(" ") } });
        }, "btn-ghost"),
        actionButton("Guardar y arrancar", async () => {
          const vars = {};
          Object.entries(values).forEach(([key, select]) => {
            const axis = snap.catalog.axes.find((item) => item.key === key);
            if (select.value && axis && select.value !== axis.default) vars[key] = select.value;
          });
          const saved = await post("/api/env", { changes: { EXTRA_ARGS: compose().join(" ") } });
          if (!saved) return;
          if (Object.keys(vars).length) await post("/api/start", { vars });
          else await post("/api/start", { from_env: true });
        }, "btn-accent", !snap.ready)));
  }

  // ---------------------------------------------------------------- vista: instalar

  function viewInstall(snap) {
    const step = state.installStep ?? 0;
    const titles = [
      ["Requisitos del sistema", "Lo que hace falta para que Docker pueda usar la GPU."],
      ["Dónde se guardan los datos", "Rutas y permisos. Se escriben en el fichero .env."],
      ["Modelos", "Descarga lo que falte o deja tus propios ficheros en cada carpeta."],
      ["Construir la imagen", imageSubtitle(snap)],
      ["Arrancar", "Último paso: levantar el servicio."],
    ];

    const progress = el("div", { class: "steps" },
      ...Array.from({ length: 5 }, (_, i) => el("div", { class: `step ${i <= step ? "done" : ""}` })));

    const renderers = [installRequirements, installPaths, installModels, installImage, installLaunch];
    const body = el("div", { class: "stack" }, ...renderers[step](snap));

    const back = el("button", { class: "btn btn-ghost", text: "Atrás", disabled: step === 0 ? true : null,
      onclick: () => { state.installStep = Math.max(0, step - 1); state.forceRender = true; renderViewContent(state.snap); } });
    // Solo Docker, Compose y la GPU paran el paso 0. El .env y la imagen se
    // crean en los pasos siguientes: si también bloquearan, un clon nuevo no
    // podría salir de aquí.
    const blockedHere = (step === 0 && externalBlockers(snap).length > 0)
      || (step === 2 && downloadsActive(snap));
    const next = el("button", { class: "btn btn-accent", text: step === 4 ? "Terminar" : "Continuar",
      "data-blocked": blockedHere ? "1" : null,
      disabled: blockedHere ? true : null,
      onclick: async () => {
        if (state.installAdvancing) return;
        state.installAdvancing = true;
        try {
          if (step === 1) {
            const saved = await savePaths();
            if (!saved) return;
          }
          if (step === 4) { state.installStep = 0; go("launch"); return; }
          state.installStep = step + 1;
          state.forceRender = true; renderViewContent(state.snap);
        } finally {
          state.installAdvancing = false;
        }
      } });

    return el("div", { class: "stack-lg" },
      el("div", { class: "stack" },
        el("p", { class: "eyebrow", text: `Paso ${step + 1} de 5 · ${["Requisitos", "Rutas", "Modelos", "Imagen", "Arrancar"][step]}` }),
        el("h1", { class: "hero", text: titles[step][0] }),
        el("p", { text: titles[step][1] }),
        progress),
      body,
      el("div", { class: "row" }, back, el("span", { class: "spacer" }), next));
  }

  function externalBlockers(snap) {
    return (snap.blockers || []).filter((key) => key === "docker" || key === "compose" || key === "gpu");
  }

  function installRequirements(snap) {
    const external = externalBlockers(snap);
    const later = (snap.blockers || []).filter((key) => key === "env" || key === "image");
    let banner;
    if (external.length) {
      banner = el("div", { class: "banner banner-err" }, el("h3", { text: "Todavía no puedes continuar" }),
        el("p", { class: "small", text: "Falta Docker, Compose o una GPU utilizable. El .env y la imagen se resuelven más adelante." }),
        refreshButton());
    } else if (later.length) {
      banner = el("div", { class: "banner banner-info" }, el("h3", { text: "Puedes continuar" }),
        el("p", { class: "small", text: "El fichero .env y la imagen se crean en los pasos siguientes. Los avisos amarillos no paran el asistente." }));
    } else {
      banner = el("div", { class: "banner banner-info" }, el("h3", { text: "Lo imprescindible está en su sitio" }),
        el("p", { class: "small", text: "Los avisos amarillos no impiden arrancar, pero conviene leerlos." }));
    }
    return [
      el("p", { class: "small", text: "La app comprueba los requisitos pero no instala nada del sistema: los comandos que aparecen aquí los ejecutas tú. Es la única parte que pide permisos de administrador." }),
      ...snap.requirements.flatMap(requirementRow),
      banner,
    ];
  }

  function installPaths(snap) {
    const values = snap.env.values;
    const repo = (snap.repo || "").replace(/\/$/, "");
    const dataDefault = repo ? `${repo}/models` : "/workspace/forge-data";
    const extensionsDefault = repo ? `${repo}/extensions` : `${dataDefault}/extensions`;
    state.pathFields = {
      DATA_PATH: inputText(values.DATA_PATH || dataDefault),
      EXTENSIONS_PATH: inputText(values.EXTENSIONS_PATH || extensionsDefault),
      PUID: inputText(values.PUID || "1000"),
      PGID: inputText(values.PGID || "1000"),
    };
    const field = (key, title, hint) =>
      el("label", { class: "field" }, el("span", {}, title, el("span", { class: "hint", text: ` · ${hint}` })), state.pathFields[key]);

    return [
      el("p", { class: "small", text: "Se guardan en el .env del repo. El resto de la app y el Makefile las usarán tal cual." }),
      el("div", { class: "card stack" }, field("DATA_PATH", "Carpeta de datos", "modelos, salidas y configuración"),
        field("EXTENSIONS_PATH", "Carpeta de extensiones", "por defecto, extensions junto al proyecto")),
      el("div", { class: "card stack" },
        el("h2", { class: "section", text: "Usuario del contenedor" }),
        el("p", { class: "small", text: "Si no coinciden con los tuyos, las imágenes de salida quedarán a nombre de root y no podrás borrarlas desde el escritorio." }),
        field("PUID", "UID", "tu identificador de usuario"), field("PGID", "GID", "tu identificador de grupo")),
    ];
  }

  async function savePaths() {
    if (!state.pathFields) return;
    const changes = {};
    Object.entries(state.pathFields).forEach(([key, input]) => { changes[key] = input.value.trim(); });
    return post("/api/env", { changes });
  }

  const downloadsActive = (snap) =>
    Object.values((snap && snap.downloads) || {}).some((d) => d.status === "running");

  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

  function formatBytes(bytes) {
    if (!bytes) return "0 MB";
    const gb = bytes / 1024 ** 3;
    return gb >= 1 ? `${gb.toFixed(2)} GB` : `${Math.round(bytes / 1024 ** 2)} MB`;
  }

  function progressText(job) {
    if (!job.total) return `${formatBytes(job.received)} descargados`;
    const pct = Math.floor((job.received / job.total) * 100);
    return `${pct}% · ${formatBytes(job.received)} de ${formatBytes(job.total)}`;
  }

  // El sondeo no repinta la vista por cada megabyte: mueve las barras en sitio.
  function updateDownloadBars(snap) {
    Object.values(snap.downloads || {}).forEach((job) => {
      const bar = document.querySelector(`[data-dl-bar="${job.id}"]`);
      if (!bar) return;
      const pct = job.total ? Math.min(100, (job.received / job.total) * 100) : 0;
      bar.style.width = `${pct}%`;
      const label = document.querySelector(`[data-dl-text="${job.id}"]`);
      if (label) label.textContent = progressText(job);
    });
  }

  function downloadEntry(snap, item, optional) {
    const job = (snap.downloads || {})[item.id];
    if (job && job.status === "running") {
      const pct = job.total ? Math.min(100, (job.received / job.total) * 100) : 0;
      return el("div", { class: "download stack", style: "gap:4px" },
        el("div", { class: "row" },
          el("span", { class: "small", text: item.label }),
          el("span", { class: "spacer" }),
          el("button", { class: "btn btn-ghost btn-sm", text: "Cancelar",
            onclick: () => post("/api/download-cancel", { id: item.id }) })),
        el("div", { class: "progress" }, el("div", { class: "progress-bar", "data-dl-bar": item.id, style: `width:${pct}%` })),
        el("p", { class: "small faint", "data-dl-text": item.id, text: progressText(job) }));
    }
    if (item.present) {
      return el("div", { class: "row" }, dot("ok"), el("span", { class: "small", text: item.label }),
        el("span", { class: "small faint", text: "· ya está" }));
    }
    const failed = job && job.status === "error";
    return el("div", { class: "stack", style: "gap:4px" },
      el("button", { class: `btn ${optional ? "btn-ghost" : "btn-accent"} btn-sm download-btn`,
        text: `${failed ? "Reintentar" : "Descargar"} ${item.label}${item.size ? ` · ${item.size}` : ""}`,
        onclick: () => post("/api/download", { id: item.id }) }),
      failed ? el("p", { class: "small err", text: job.error }) : null);
  }

  function installModels(snap) {
    return [
      el("p", { class: "small", text: "Los modelos no van dentro de la imagen: son demasiado grandes y cada uno tiene su licencia. Si a una carpeta le falta, puedes descargarlo desde aquí; se guarda directamente en ella. Cuenta los .safetensors y .gguf de la carpeta y sus subcarpetas." }),
      el("div", { class: "card" }, ...snap.models.map((model) =>
        el("div", { class: "model-row" },
          dot(model.count ? "ok" : "idle"),
          el("div", { class: "stack", style: "gap:2px" },
            el("h3", { class: "sub", text: model.title }),
            el("p", { class: "small", text: model.what }),
            el("p", { class: "path", text: model.path }),
            el("p", { class: "small faint", text: model.how }),
            model.downloads.length
              ? el("div", { class: "stack downloads", style: "gap:8px" }, ...model.downloads.map((item) => downloadEntry(snap, item, model.key === "lora")))
              : null),
          el("div", { class: "row" },
            el("span", { class: `pill ${model.count ? "pill-ok" : "pill-dim"}`,
              text: model.count ? plural(model.count, "modelo", "modelos") : "ninguno" }),
            el("button", { class: "btn btn-ghost btn-sm", text: "Abrir", onclick: () => post("/api/open", { path: model.path }) }))))),
      downloadsActive(snap)
        ? el("div", { class: "banner banner-warn" }, el("h3", { text: "Descargando" }),
          el("p", { class: "small", text: "Podrás continuar cuando terminen las descargas, o si las cancelas." }))
        : el("div", { class: "banner banner-info" }, el("h3", { text: "¿Los tienes en otro sitio?" }),
          el("p", { class: "small", text: "Puedes apuntar la carpeta de datos a donde ya estén, o dejar un enlace simbólico dentro." })),
    ];
  }

  function imageSubtitle(snap) {
    const local = (snap.image && snap.image.advice) || "Se construye forge-neo:latest desde este repositorio.";
    const remote = snap.remote && snap.remote.advice;
    return remote ? `${local} ${remote}` : local;
  }

  function installImage(snap) {
    const img = snap.image;
    const build = (label, variant, noCache, kind) =>
      actionButton(label, () => post("/api/build", { variant, no_cache: Boolean(noCache) }), kind);
    let verdict;
    if (!img.exists) {
      verdict = build("Construir forge-neo:latest", "latest", false, "btn-accent");
    } else if (img.rebuild) {
      const when = img.created ? `Construida el ${img.created}` : "Conviene reconstruirla";
      verdict = el("div", { class: "stack" },
        el("div", { class: "banner banner-warn" }, el("h3", { text: when }),
          el("p", { class: "small", text: `Ocupa ${img.size || "un tamaño desconocido"}. Con la caché, reconstruir suele tardar unos minutos.` })),
        build("Reconstruir", "latest", false, "btn-accent"));
    } else {
      const when = img.created ? `Construida el ${img.created}` : "La imagen ya existe";
      verdict = el("div", { class: "stack" },
        el("div", { class: "banner banner-info" }, el("h3", { text: when }),
          el("p", { class: "small", text: `Ocupa ${img.size || "un tamaño desconocido"}. Puedes continuar sin reconstruirla.` })),
        build("Reconstruir igualmente", "latest", false, "btn-ghost"));
    }

    return [
      el("p", { class: "small", text: "El arranque usa forge-neo:latest. Los modelos y la carpeta de extensiones se montan aparte: cambiarlos no pide otra imagen." }),
      el("div", { class: "card stack" }, el("h2", { class: "section", text: "Imagen base" }),
        el("p", { class: "small", text: "Es la que construye docker compose build: Forge Neo, los parches y builtin-extensions." }),
        verdict),
      sageCard(snap),
      remoteCard(snap),
      el("div", { class: "card stack" }, el("h2", { class: "section", text: "Otras variantes" }),
        el("p", { class: "small", text: "CUDA 12 si tu driver no llega a CUDA 13. La slim ocupa menos y pierde ReActor. Ninguna de las dos incluye SageAttention." }),
        el("div", { class: "row wrap" },
          actionButton("Variante CUDA 12", () => post("/api/build", { variant: "cuda12" }), "btn-ghost"),
          actionButton("Variante slim", () => post("/api/build", { variant: "slim" }), "btn-ghost"),
          actionButton("Reconstruir sin caché", () => post("/api/build", { variant: "latest", no_cache: true }), "btn-ghost"))),
    ];
  }

  function sageCard(snap) {
    const built = Boolean(snap.image && snap.image.sage);
    return el("div", { class: "card stack" },
      el("div", { class: "row" },
        el("h2", { class: "section", text: "SageAttention" }),
        el("span", { class: "spacer" }),
        el("span", {
          class: `pill ${built ? "pill-ok" : "pill-dim"}`,
          text: built ? "imagen :sage lista" : "opcional",
        })),
      el("p", { class: "small", text: "Si lo quieres, hay que decidirlo aquí: el wheel se hornea en el build y no se puede añadir después sin reconstruir. Sale la imagen forge-neo:sage; no sustituye a :latest. El arranque normal sigue con la base, y Sage solo entra si luego eliges atención sage o sage-triton." }),
      el("p", { class: "small", text: "Es experimental y no es bit-exacto. En imagen, CK INT8 suele ir mejor; Sage tiene sentido sobre todo en secuencias muy largas." }),
      actionButton(
        built ? "Reconstruir forge-neo:sage" : "Construir forge-neo:sage",
        () => post("/api/build", { variant: "sage" }),
        "btn-ghost",
      ));
  }

  function remoteCard(snap) {
    const remote = snap.remote || {};
    const buttons = [
      actionButton("Buscar versión nueva", () => post("/api/fetch"), "btn-ghost"),
    ];
    if (remote.can_update) {
      buttons.unshift(actionButton("Traer cambios y reconstruir", () => post("/api/update-image"), "btn-accent"));
    }
    return el("div", { class: "card stack" },
      el("h2", { class: "section", text: "Versión en el remoto" }),
      el("p", { class: "small", text: remote.advice || "Pulsa buscar para consultar el remoto. Tus ficheros no cambian hasta que traigas los cambios." }),
      el("div", { class: "row wrap" }, ...buttons));
  }

  function installLaunch(snap) {
    if (!snap.docker.daemon || !snap.image.exists) {
      return [el("div", { class: "banner banner-warn" }, el("h3", { text: "Aún no se puede arrancar" }),
        el("p", { class: "small", text: "Falta la imagen o Docker no responde. Vuelve a los pasos anteriores." }))];
    }
    return [
      el("div", { class: "card stack" }, el("h2", { class: "section", text: "Arrancar con el perfil automático" }),
        el("p", { class: "small", text: "Es el mismo arranque que 'make up': usa el EXTRA_ARGS del .env y la imagen :latest." }),
        actionButton("Arrancar ahora", () => post("/api/start", { from_env: true }), "btn-accent")),
      snap.image.sage
        ? el("div", { class: "banner banner-info" },
          el("h3", { text: "SageAttention está en forge-neo:sage" }),
          el("p", { class: "small", text: "Este botón no la usa. Para Sage, en Arrancar elige atención sage o sage-triton." }))
        : null,
      el("div", { class: "banner banner-info" }, el("h3", { text: "Después del primer arranque" }),
        el("p", { class: "small", text: "La WebUI tarda un par de minutos en cargar los modelos. Si :7860 responde en blanco, espera." })),
    ];
  }

  // ---------------------------------------------------------------- vista: desinstalar

  function viewUninstall(snap) {
    const checks = {};
    state.removeChecks = checks;
    const confirm = el("input", { type: "text", class: "mono", placeholder: "Escribe la ruta exacta para habilitar el borrado" });

    const level = (key, title, reversible, enabled, description, consequence) => {
      const toggle = el("input", { type: "checkbox", disabled: enabled ? null : true });
      checks[key] = toggle;
      return el("div", { class: "card stack" },
        el("div", { class: "row row-top" },
          el("div", { class: "stack", style: "gap:2px;flex:1" },
            el("h3", { class: "sub", text: title }), el("p", { class: "small", text: description })),
          el("span", { class: `pill ${reversible ? "pill-ok" : "pill-err"}`, text: reversible ? "reversible" : "permanente" }),
          el("label", { class: "switch" }, toggle, el("span", { class: "track" }))),
        el("p", { class: "small faint", text: `Si lo haces: ${consequence}` }),
        !enabled ? el("p", { class: "small faint", text: "Ahora mismo no hay nada que borrar aquí." }) : null);
    };

    const dataSwitch = el("input", { type: "checkbox", disabled: true });
    checks.data = dataSwitch;
    confirm.addEventListener("input", () => {
      const matches = confirm.value.trim() === snap.paths.data;
      dataSwitch.disabled = !matches;
      if (!matches) dataSwitch.checked = false;
    });

    return el("div", { class: "stack-lg" },
      header("Desinstalar", "Marca lo que quieres quitar. Nada está seleccionado y los dos primeros niveles son reversibles."),
      level("container", "Contenedor", true, snap.container.exists,
        "Para el servicio y elimina el contenedor. Es lo mismo que 'make down'. La imagen y los datos se quedan.",
        "se vuelve a crear la próxima vez que arranques."),
      level("image", "Imagen", true, snap.image.exists,
        `Elimina forge-neo:latest de Docker (${snap.image.size || "tamaño desconocido"}).`,
        "reconstruirla tarda 20-30 minutos, pero no pierdes nada."),
      level("extensions", "Extensiones sembradas", false, snap.seeded_extensions.length > 0,
        `Borra las que copió este repo: ${snap.seeded_extensions.join(", ") || "ninguna"}. Las instaladas desde Forge no se tocan.`,
        "se vuelven a copiar al preparar el árbol de datos; si modificaste alguna, perderás cambios."),
      el("div", { class: "card stack" },
        el("div", { class: "banner banner-err" }, el("h3", { text: "Árbol de datos: irreversible" }),
          el("p", { class: "small", text: `Modelos, salidas, configuración y extensiones. Unos ${snap.data_size || "tamaño desconocido"}. Los pesos habrá que descargarlos otra vez.` })),
        el("p", { class: "path", text: snap.paths.data }),
        el("div", { class: "row row-top" },
          el("div", { class: "stack", style: "gap:2px;flex:1" },
            el("h3", { class: "sub", text: "Eliminar todos los datos" }),
            el("p", { class: "small", text: "Sin vuelta atrás. Escribir la ruta es la confirmación." })),
          el("label", { class: "switch" }, dataSwitch, el("span", { class: "track" }))),
        confirm),
      el("div", { class: "row" },
        el("button", { class: "btn btn-danger", text: "Ejecutar lo marcado", onclick: () => executeRemoval(confirm) }),
        el("span", { class: "spacer" }),
        el("span", { class: "small faint", id: "remove-summary" })));
  }

  async function executeRemoval(confirmInput) {
    const marked = Object.entries(state.removeChecks || {}).filter(([, input]) => input.checked).map(([key]) => key);
    if (!marked.length) { toast("No has marcado nada"); return; }
    // Un solo nivel por vez: cada uno cambia el estado del que dependen los demás.
    const target = marked[0];
    if (target === "data") {
      const snap = state.snap;
      if (!window.confirm(`Se va a borrar ${snap.paths.data} COMPLETO (modelos, salidas, configuración).\n\n¿Seguro?`)) return;
      await post("/api/remove", { target, confirm: confirmInput.value.trim() });
      return;
    }
    await post("/api/remove", { target });
  }

  // ---------------------------------------------------------------- piezas comunes

  const header = (title, subtitle) =>
    el("div", { class: "stack" }, el("h1", { class: "hero", text: title }), subtitle ? el("p", { text: subtitle }) : null);

  const inputText = (value, extra = {}) => el("input", { type: "text", value, ...extra });

  const refreshButton = () =>
    el("button", { class: "btn btn-ghost", text: "Volver a comprobar", onclick: () => poll() });

  function actionButton(label, handler, cls = "btn-ghost", disabled = false) {
    return el("button", {
      class: `btn ${cls}`,
      text: label,
      disabled: disabled ? true : null,
      "data-blocked": disabled ? "1" : null,
      onclick: handler,
    });
  }

  async function post(path, body = {}) {
    try {
      const data = await api(path, { method: "POST", body });
      if (data.task) watchTask(data.task);
      if (data.summary) toast(data.summary, data.ok ? "ok" : "err");
      if (data.ok && !data.task) poll();
      return data;
    } catch (err) {
      toast(err.message, "err");
      return null;
    }
  }

  // ---------------------------------------------------------------- consola

  const CONSOLE_WIDTH_KEY = "neo.console.width";
  const CONSOLE_HEIGHT_KEY = "neo.console.height";
  const CONSOLE_FOLLOW_KEY = "neo.console.follow";
  const CONSOLE_WIDTH_DEFAULT = 420;
  const CONSOLE_HEIGHT_DEFAULT = 260;
  const CONSOLE_MIN_WIDTH = 320;
  const CONSOLE_MIN_HEIGHT = 160;
  const CONSOLE_CONTENT_MIN = 320;

  function consoleStacked() {
    return window.matchMedia("(max-width: 1180px)").matches;
  }

  function readStored(key) {
    try {
      const n = Number(localStorage.getItem(key));
      return Number.isFinite(n) && n > 0 ? n : null;
    } catch {
      return null;
    }
  }

  function writeStored(key, value) {
    try { localStorage.setItem(key, String(value)); } catch { /* almacenamiento bloqueado */ }
  }

  function clampConsoleWidth(px) {
    const max = Math.max(CONSOLE_MIN_WIDTH, $(".main").clientWidth - CONSOLE_CONTENT_MIN);
    return Math.round(Math.min(max, Math.max(CONSOLE_MIN_WIDTH, px)));
  }

  function clampConsoleHeight(px) {
    const max = Math.max(CONSOLE_MIN_HEIGHT, $(".main").clientHeight - 180);
    return Math.round(Math.min(max, Math.max(CONSOLE_MIN_HEIGHT, px)));
  }

  function applyConsoleSize(px, stacked = consoleStacked()) {
    const main = $(".main");
    const sash = $("#console-sash");
    if (stacked) main.style.setProperty("--console-height", `${px}px`);
    else main.style.setProperty("--console-width", `${px}px`);
    const max = stacked
      ? Math.max(CONSOLE_MIN_HEIGHT, main.clientHeight - 180)
      : Math.max(CONSOLE_MIN_WIDTH, main.clientWidth - CONSOLE_CONTENT_MIN);
    sash.setAttribute("aria-orientation", stacked ? "horizontal" : "vertical");
    sash.setAttribute("aria-valuemin", String(stacked ? CONSOLE_MIN_HEIGHT : CONSOLE_MIN_WIDTH));
    sash.setAttribute("aria-valuemax", String(Math.round(max)));
    sash.setAttribute("aria-valuenow", String(px));
  }

  function followOn() {
    return $("#console-follow").checked;
  }

  // Si está marcada, la salida nueva baja al final sola. Lo que el usuario deja
  // marcado se recuerda entre sesiones.
  function storedFollow() {
    try { return localStorage.getItem(CONSOLE_FOLLOW_KEY) !== "0"; } catch { return true; }
  }

  function scrollConsoleToEnd() {
    const box = $("#console");
    box.scrollTop = box.scrollHeight;
  }

  function initConsoleChrome() {
    const stacked = consoleStacked();
    const saved = readStored(stacked ? CONSOLE_HEIGHT_KEY : CONSOLE_WIDTH_KEY);
    const initial = stacked
      ? clampConsoleHeight(saved || CONSOLE_HEIGHT_DEFAULT)
      : clampConsoleWidth(saved || CONSOLE_WIDTH_DEFAULT);
    applyConsoleSize(initial, stacked);

    const sash = $("#console-sash");
    const box = $("#console");
    const follow = $("#console-follow");
    follow.checked = storedFollow();
    let drag = null;
    // Subir a leer pausa el seguimiento sin tocar la preferencia guardada: la
    // casilla se desmarca sola y se rearma al volver al final.
    let autoPaused = false;

    sash.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0 || $("#console-wrap").classList.contains("collapsed")) return;
      const stackedNow = consoleStacked();
      drag = {
        pointerId: ev.pointerId,
        stacked: stackedNow,
        start: stackedNow ? ev.clientY : ev.clientX,
        size: stackedNow
          ? $("#console-wrap").getBoundingClientRect().height
          : $("#console-wrap").getBoundingClientRect().width,
      };
      sash.classList.add("dragging");
      document.body.classList.add("console-resizing", stackedNow ? "console-resizing-row" : "console-resizing-col");
      try { sash.setPointerCapture(ev.pointerId); } catch { /* el puntero ya no está activo */ }
      ev.preventDefault();
    });

    sash.addEventListener("pointermove", (ev) => {
      if (!drag || ev.pointerId !== drag.pointerId) return;
      const delta = (drag.stacked ? ev.clientY : ev.clientX) - drag.start;
      const next = drag.stacked
        ? clampConsoleHeight(drag.size - delta)
        : clampConsoleWidth(drag.size - delta);
      applyConsoleSize(next, drag.stacked);
    });

    const endDrag = (ev) => {
      if (!drag || ev.pointerId !== drag.pointerId) return;
      const stackedNow = drag.stacked;
      drag = null;
      sash.classList.remove("dragging");
      document.body.classList.remove("console-resizing", "console-resizing-row", "console-resizing-col");
      const prop = stackedNow ? "--console-height" : "--console-width";
      const px = parseInt(getComputedStyle($(".main")).getPropertyValue(prop), 10);
      if (px) writeStored(stackedNow ? CONSOLE_HEIGHT_KEY : CONSOLE_WIDTH_KEY, px);
    };
    sash.addEventListener("pointerup", endDrag);
    sash.addEventListener("pointercancel", endDrag);

    sash.addEventListener("dblclick", () => {
      if ($("#console-wrap").classList.contains("collapsed")) return;
      const stackedNow = consoleStacked();
      const next = stackedNow
        ? clampConsoleHeight(CONSOLE_HEIGHT_DEFAULT)
        : clampConsoleWidth(CONSOLE_WIDTH_DEFAULT);
      applyConsoleSize(next, stackedNow);
      writeStored(stackedNow ? CONSOLE_HEIGHT_KEY : CONSOLE_WIDTH_KEY, next);
    });

    sash.addEventListener("keydown", (ev) => {
      if ($("#console-wrap").classList.contains("collapsed")) return;
      const stackedNow = consoleStacked();
      const step = ev.shiftKey ? 48 : 16;
      const prop = stackedNow ? "--console-height" : "--console-width";
      const current = parseInt(getComputedStyle($(".main")).getPropertyValue(prop), 10)
        || (stackedNow ? CONSOLE_HEIGHT_DEFAULT : CONSOLE_WIDTH_DEFAULT);
      let next = null;
      if (!stackedNow && (ev.key === "ArrowLeft" || ev.key === "ArrowRight")) {
        next = clampConsoleWidth(current + (ev.key === "ArrowLeft" ? step : -step));
      } else if (stackedNow && (ev.key === "ArrowUp" || ev.key === "ArrowDown")) {
        next = clampConsoleHeight(current + (ev.key === "ArrowUp" ? step : -step));
      }
      if (next === null) return;
      applyConsoleSize(next, stackedNow);
      writeStored(stackedNow ? CONSOLE_HEIGHT_KEY : CONSOLE_WIDTH_KEY, next);
      ev.preventDefault();
    });

    window.addEventListener("resize", () => {
      if (drag) return;
      const stackedNow = consoleStacked();
      const prop = stackedNow ? "--console-height" : "--console-width";
      const current = parseInt(getComputedStyle($(".main")).getPropertyValue(prop), 10);
      const raw = current || readStored(stackedNow ? CONSOLE_HEIGHT_KEY : CONSOLE_WIDTH_KEY)
        || (stackedNow ? CONSOLE_HEIGHT_DEFAULT : CONSOLE_WIDTH_DEFAULT);
      applyConsoleSize(stackedNow ? clampConsoleHeight(raw) : clampConsoleWidth(raw), stackedNow);
    });

    follow.addEventListener("change", () => {
      autoPaused = false;
      writeStored(CONSOLE_FOLLOW_KEY, follow.checked ? "1" : "0");
      if (follow.checked) scrollConsoleToEnd();
    });

    box.addEventListener("scroll", () => {
      if (drag) return;
      const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 8;
      if (!atEnd) {
        if (!follow.checked) return;
        autoPaused = true;
        follow.checked = false;
        return;
      }
      if (!autoPaused) return;
      autoPaused = false;
      follow.checked = true;
    });
  }

  function watchTask(task) {
    state.task = task;
    state.mode = "task";
    state.lines = 0;
    state.cancelled = false;
    state.pumpGen = (state.pumpGen || 0) + 1;
    $("#console").replaceChildren();
    $("#console-follow").checked = storedFollow();
    $("#console-title").textContent = task.title || "Consola";
    setConsolePill("en marcha", "warn");
    $("#btn-cancel").hidden = false;
    setConsoleCollapsed(false);
    pump(state.pumpGen);
  }

  // Log de Forge en vivo. Es otra fuente distinta a la tarea: `make up` termina
  // en cuanto el contenedor levanta, pero Forge sigue escupiendo líneas después.
  // `chain` encadena el log donde acabó la salida de la tarea (al arrancar se ve
  // el make y luego lo que dice Forge); si el contenedor es otro, el servidor
  // devuelve el cursor a cero porque su arranque es justo lo que hay que ver.
  function watchLogs({ chain = false } = {}) {
    state.mode = "logs";
    state.pumpGen = (state.pumpGen || 0) + 1;
    if (!chain) {
      $("#console").replaceChildren();
      setConsoleCollapsed(false);
      state.logLines = 0;
      state.logKey = "";
    }
    $("#console-follow").checked = storedFollow();
    $("#console-title").textContent = "Log de Forge Neo";
    setConsolePill("en vivo", "ok");
    $("#btn-cancel").hidden = true;
    pumpLogs(state.pumpGen);
  }

  function stopLogs() {
    if (state.mode !== "logs") return;
    state.mode = "idle";
    state.pumpGen = (state.pumpGen || 0) + 1;
    setConsolePill("detenido", "dim");
  }

  function setConsolePill(text, kind) {
    const pill = $("#console-state");
    pill.textContent = text;
    pill.className = `pill pill-${kind}`;
  }

  function setConsoleCollapsed(collapsed) {
    $("#console-wrap").classList.toggle("collapsed", collapsed);
    $("#btn-toggle").textContent = collapsed ? "Mostrar" : "Ocultar";
  }

  async function pump(gen) {
    if (gen !== state.pumpGen) return;
    try {
      const data = await api(`/api/logs?since=${state.lines}`);
      if (gen !== state.pumpGen) return;
      appendLines(data.lines || []);
      state.lines = data.sent ?? state.lines + (data.lines || []).length;
      if (data.done) {
        finishTask(data);
        return;
      }
    } catch { /* el servidor puede estar cerrando: se reintenta */ }
    setTimeout(() => pump(gen), 400);
  }

  // Sin final: el contenedor sigue escupiendo. Si el seguidor del servidor se
  // cae (contenedor parado), se avisa pero no se borra lo ya leído.
  async function pumpLogs(gen) {
    if (gen !== state.pumpGen) return;
    try {
      const key = encodeURIComponent(state.logKey || "");
      const data = await api(`/api/container-logs?since=${state.logLines || 0}&key=${key}`);
      if (gen !== state.pumpGen) return;
      appendLines(data.lines || []);
      state.logKey = data.key;
      state.logLines = data.sent ?? state.logLines + (data.lines || []).length;
      // El seguidor puede caer y volver al recrear el contenedor: el indicador
      // sigue su estado en cada vuelta, no solo cuando se cae.
      setConsolePill(data.following ? "en vivo" : "sin contenedor", data.following ? "ok" : "dim");
    } catch { /* el servidor puede estar cerrando: se reintenta */ }
    setTimeout(() => pumpLogs(gen), 700);
  }

  function appendLines(lines) {
    if (!lines.length) return;
    const box = $("#console");
    const frag = document.createDocumentFragment();
    lines.forEach((line) => {
      const span = el("span", { class: line.stream === "stderr" ? "l-err" : null });
      span.textContent = line.text + "\n";
      frag.append(span);
    });
    const follow = followOn();
    box.append(frag);
    if (follow) box.scrollTop = box.scrollHeight;
  }

  function finishTask(data) {
    const cancelled = data.cancelled;
    const ok = !cancelled && data.returncode === 0;
    setConsolePill(cancelled ? "cancelado" : ok ? "listo" : `error ${data.returncode}`,
      cancelled ? "dim" : ok ? "ok" : "err");
    $("#btn-cancel").hidden = true;
    const box = $("#console");
    const note = el("span", { class: cancelled ? "l-dim" : ok ? "l-ok" : "l-err", text: cancelled ? "\nCancelado.\n" : ok ? "\nListo.\n" : `\nTerminó con errores (${data.returncode}).\n` });
    const follow = followOn();
    box.append(note);
    if (follow) box.scrollTop = box.scrollHeight;
    if (!cancelled) toast(ok ? "Terminado" : `Terminó con errores (${data.returncode})`, ok ? "ok" : "err");
    state.task = null;
    // La tarea acaba de terminar: se deja su salida en pantalla y el sondeo
    // siguiente encadena el log del contenedor debajo, si está arriba.
    state.mode = "task";
    poll();
  }

  function updateTaskUi(snap) {
    if (snap.busy && !state.task && state.mode !== "logs") {
      // Comando lanzado antes de recargar la página (o desde otra pestaña): se
      // adopta para poder leer su salida en vez de quedarse en "en marcha".
      if (snap.task) {
        watchTask(snap.task);
        return;
      }
      setConsolePill("en marcha", "warn");
      $("#btn-cancel").hidden = false;
    } else if (!snap.busy && state.mode !== "task") {
      $("#btn-cancel").hidden = true;
    }
    document.querySelectorAll(".btn-accent").forEach((button) => {
      if (button.dataset.blocked === "1") return;
      button.disabled = !!snap.busy;
    });
  }

  // ---------------------------------------------------------------- arranque

  document.querySelectorAll(".nav-item").forEach((button) =>
    button.addEventListener("click", () => go(button.dataset.view)));

  $("#btn-cancel").addEventListener("click", async () => {
    state.cancelled = true;
    await post("/api/cancel");
  });

  $("#btn-toggle").addEventListener("click", () => {
    setConsoleCollapsed(!$("#console-wrap").classList.contains("collapsed"));
  });

  initConsoleChrome();

  $("#btn-quit").addEventListener("click", async () => {
    if (!window.confirm("¿Cerrar la GUI? El contenedor seguirá como esté.")) return;
    await post("/api/quit");
    document.body.replaceChildren(el("p", {
      style: "padding:40px;color:#9AA3AF",
      text: "GUI cerrada. Puedes cerrar esta pestaña.",
    }));
  });

  poll();
  setInterval(() => { if (!state.task) poll(); }, 2500);
  setInterval(() => { if (!state.task && downloadsActive(state.snap)) poll(); }, 1000);
})();
