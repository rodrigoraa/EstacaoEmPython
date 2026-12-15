(() => {
  const open = document.getElementById("gerar-story");
  const dialog = document.getElementById("story-dialog");
  const status = dialog.querySelector('[role="status"]');
  const canvas = dialog.querySelector("canvas");
  const actions = dialog.querySelector(".story-actions");
  const download = actions.querySelector("a");
  const share = actions.querySelector("button");
  const models = dialog.querySelectorAll("[data-model]");
  let file;
  let version = 0;

  async function loadImage(src) {
    const image = new Image();
    image.src = src;
    await image.decode();
    return image;
  }

  function drawPost(data, model, image) {
    const portrait = model === "tempo-agora";
    canvas.width = portrait ? 1080 : 1254;
    canvas.height = portrait ? 1920 : 1254;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    const navy = "#021644";
    const blue = ["#042e65", "#021b41", "#011d46"];
    const yellow = ["#ffca00", "#ffdb05", "#ffbe00"];
    const red = ["#f2080c", "#c30000", "#890003"];

    function band(x, y, w, h, radius, colors) {
      const bg = ctx.createLinearGradient(0, y, 0, y + h);
      colors.forEach((color, i) => bg.addColorStop(i / (colors.length - 1), color));
      ctx.fillStyle = bg;
      ctx.beginPath();
      ctx.roundRect(x, y, w, h, radius);
      ctx.fill();
    }
    function label(text, x, y, size, maxWidth, color = "white", italic = true) {
      ctx.save();
      ctx.translate(x, y);
      if (italic) ctx.transform(1, 0, -.18, 1, 0, 0);
      ctx.font = '900 ' + size + 'px "Arial Black", system-ui, sans-serif';
      ctx.textAlign = "center";
      ctx.textBaseline = "alphabetic";
      ctx.fillStyle = color;
      const metrics = ctx.measureText(text);
      const baseline = (metrics.actualBoundingBoxAscent - metrics.actualBoundingBoxDescent) / 2;
      ctx.fillText(text, 0, baseline, maxWidth);
      ctx.restore();
    }
    function ribbon(x, y, slope, w, h, colors, text, size, color) {
      ctx.save();
      ctx.translate(x, y);
      ctx.rotate(slope);
      ctx.save();
      ctx.transform(1, 0, -.25, 1, 0, 0);
      band(-w / 2, -h / 2, w, h, 16, colors);
      ctx.restore();
      label(text, 0, 0, size, w - 20, color);
      ctx.restore();
    }

    if (portrait || model === "temperatura") {
      const ice = ["#ffffff", "#f5fbff", "#c2e5ff"];
      const sky = ["#0873cb", "#003e95", "#002356"];
      const heat = ["#ff7200", "#eb3300", "#ae1500"];
      const heatAlert = data.alertas?.calor === true;
      const coldAlert = data.alertas?.frio === true;
      const alert = heatAlert || coldAlert;
      const date = data.data_leitura.split("-").reverse().join("/");
      const time = data.hora_leitura.slice(0, 5).replace(":", "h");
      const stamp = date + "  •  " + time;
      const degrees = (v) => Number.isFinite(v)
        ? v.toLocaleString("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + " °C"
        : "—";
      const temperature = degrees(data.temp);
      const feels = "Sensação térmica " + degrees(data.sensacao);
      const title = portrait ? "TEMPO AGORA" : alert ? "ALERTA" : "BOLETIM";
      const subject = heatAlert ? "DE CALOR" : coldAlert ? "DE FRIO" : "DE TEMPERATURA";
      const description = [portrait ? title : title + " " + subject, stamp, temperature, feels];

      function icon(glyph, x, y, size, color) {
        ctx.save();
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.font = '900 ' + size + 'px "Font Awesome 6 Free"';
        ctx.fillStyle = color;
        ctx.fillText(glyph, x, y);
        ctx.restore();
      }
      function plate(x, y, w, h, radius, colors) {
        ctx.save();
        ctx.shadowColor = "rgba(0, 28, 77, .55)";
        ctx.shadowBlur = 18;
        ctx.shadowOffsetY = 7;
        band(x, y, w, h, radius, ["white", "white"]);
        ctx.restore();
        band(x + 5, y + 5, w - 10, h - 10, radius - 5, colors);
      }
      function banner(x, y, w, h, colors, text, size, color) {
        ctx.save();
        ctx.translate(x, y);
        ctx.rotate(-.035);
        ctx.save();
        ctx.transform(1, 0, -.23, 1, 0, 0);
        plate(-w / 2, -h / 2, w, h, 42, colors);
        ctx.restore();
        label(text, 0, 0, size, w - 74, color);
        ctx.restore();
      }

      if (portrait) {
        banner(522, 515, 854, 156, red, title, 102);
        banner(560, 640, 733, 117, yellow, stamp, 62, navy);
        plate(306, 696, 468, 84, 42, blue);
        label("Vicentina, MS", 540, 737, 46, 398);
      } else {
        banner(566, 296, 655, 147, alert ? red : sky, title, 108);
        banner(613, 411, 736, 118, yellow, subject, 79, navy);
      }

      // A placa central é compartilhada pelo story vertical e pelo post quadrado.
      const x = portrait ? 65 : 95;
      const y = portrait ? 990 : 582;
      plate(x, y, 950, 277, 83, ice);
      icon("\uf2c9", x + 118, y + 138, 166, coldAlert ? "#0055b5" : "#df3300");
      band(x + 217, y + 24, 703, 165, 80, yellow);
      label(temperature, x + 568, y + 106, 149, 614, navy, false);
      label(feels, x + 568, y + 225, 46, 682, navy, false);

      if (portrait) {
        const readings = [
          ["\uf043", "Umidade", data.umidade.toLocaleString("pt-BR") + "%", sky],
          ["\uf72e", "Vento", data.vento_atual.toLocaleString("pt-BR") + " km/h", ["#009d89", "#00695d"]],
          ["\uf740", "Chuva no dia", data.chuva_hoje.toLocaleString("pt-BR") + " mm", blue],
        ];
        readings.forEach(([glyph, name, value, colors], i) => {
          const left = 54 + i * 330;
          plate(left, 1300, 312, 239, 42, ice);
          icon(glyph, left + 156, 1356, 64, colors[0]);
          label(name, left + 156, 1424, 38, 284, navy, false);
          band(left + 12, 1457, 288, 70, 34, colors);
          label(value, left + 156, 1492, 52, 258);
          description.push(name + " " + value);
        });
      } else {
        const low = "Mín. " + degrees(data.temp_min_dia);
        const high = "Máx. " + degrees(data.temp_max_dia);
        plate(95, 879, 464, 97, 48, sky);
        plate(581, 879, 464, 97, 48, heat);
        label(low, 327, 927, 52, 397);
        label(high, 813, 927, 52, 397);
        plate(246, 997, 648, 87, 43, blue);
        label(stamp, 570, 1040, 48, 580);
        description.push(low, high);
      }
      canvas.setAttribute("aria-label", description.join(", "));
      return;
    }

    if (model === "mes" || model === "hoje-mes") {
      const [year, month] = data.mes.split("-");
      const name = new Date(Number(year), Number(month) - 1, 1)
        .toLocaleString("pt-BR", { month: "long" });
      const period = name.toUpperCase() + " / " + year;
      const metric = (value, unit) => Number.isFinite(value)
        ? value.toLocaleString("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + " " + unit
        : "—";
      const rainTotal = metric(data.chuva_mes, "mm");
      if (model === "hoje-mes") {
        const today = metric(data.chuva_hoje, "mm");
        const date = data.data_leitura.split("-").reverse().join("/");
        const time = data.hora_leitura.slice(0, 5).replace(":", "h");
        const monthLabel = name[0].toUpperCase() + name.slice(1) + "/" + year;
        canvas.setAttribute("aria-label", [
          "Chuva de hoje (" + date + ") até " + time, today, "Acumulado de " + monthLabel, rainTotal,
        ].join(", "));
        ribbon(607, 416, -.018, 558, 70, yellow, "HOJE (" + date + ")", 60, navy);
        band(411, 461, 431, 73, 34, blue);
        label("ATÉ ÀS " + time, 626, 497, 62, 385);
        const ice = ["#e6f6ff", "#ffffff", "#d8effe"];
        band(317, 690, 240, 52, 22, ice);
        label("(até às " + time + ")", 437, 715, 37, 224, navy, false);
        band(765, 717, 290, 44, 21, ice);
        label("(" + monthLabel + ")", 910, 739, 37, 275, navy, false);
        band(128, 789, 452, 134, 64, yellow);
        label(today, 354, 856, 108, 406, navy, false);
        band(620, 789, 453, 134, 64, yellow);
        label(rainTotal, 846, 856, 108, 406, navy, false);
        return;
      }
      const high = metric(data.temp_max, "°C");
      const low = metric(data.temp_min, "°C");
      const gust = metric(data.rajada_max, "km/h");
      canvas.setAttribute("aria-label", [
        "Chuva acumulada em " + period, rainTotal, "Temperatura máxima " + high,
        "Temperatura mínima " + low, "Maior rajada " + gust,
      ].join(", "));
      band(330, 453, 551, 67, 31, blue);
      label(period, 605, 487, 55, 510);
      band(438, 711, 507, 114, 25, yellow);
      label(rainTotal, 690, 770, 113, 480, navy, false);
      band(229, 961, 227, 66, 33, ["#f58213", "#d84300", "#bf3100"]);
      label(high, 342, 994, 54, 193);
      band(548, 961, 219, 66, 33, ["#1091ba", "#00658c", "#004766"]);
      label(low, 658, 994, 54, 189);
      band(811, 961, 264, 66, 33, ["#119d75", "#007453", "#005737"]);
      label(gust, 942, 994, 51, 239);
      return;
    }

    const rain = model === "chuva";
    const alert = data.alertas?.[model] === true;
    const date = data.data_leitura.slice(2).split("-").reverse().join("/");
    const time = data.hora_leitura.slice(0, 5).replace(":", "h");
    const value = (rain ? data.chuva_hoje : data.vento_rajada_max)
      .toLocaleString("pt-BR", { maximumFractionDigits: 1 });
    const amount = value + (rain ? " mm" : " km/h");
    const title = alert ? "ALERTA" : "BOLETIM";
    canvas.setAttribute("aria-label", [
      title, rain ? "Chuva acumulada hoje" : "Rajada máxima do dia", amount, "até " + time, date,
    ].join(", "));
    if (rain) {
      if (!alert) {
        ribbon(607, 288, -.018, 363, 94, ["#ba0009", "#8e0000", "#800000"], title, 83);
        ribbon(614, 390, -.045, 594, 78, yellow, "DE CHUVA", 78, navy);
      }
      ribbon(611, 475, -.012, 449, 70, blue, "TOTAL DE HOJE", 53);
      band(658, 664, 227, 78, 24, ["#071d3f", "#021232"]);
      label(time, 770, 703, 71, 202);
      band(415, 771, 518, 134, 62, yellow);
      label(amount, 675, 839, value.includes(",") ? 116 : 133, 470, navy, false);
      band(505, 1006, 333, 72, 20, blue);
      label(date, 671, 1042, 67, 309);
    } else {
      if (!alert) {
        ribbon(679, 313, -.045, 407, 104, ["#ef0004", "#b10000", "#760000"], title, 95);
        ribbon(625, 442, -.05, 657, 96, yellow, "DE VENTO", 89, navy);
      }
      band(449, 615, 342, 98, 10, ["#eff7fd", "#ffffff", "#f5faff"]);
      label("Rajada máxima", 620, 643, 45, 332, navy, false);
      label("até " + time, 620, 690, 44, 312, navy, false);
      band(424, 733, 600, 146, 70, red);
      label(amount, 722, 808, 119, 548);
      band(496, 946, 363, 83, 32, blue);
      label(date, 676, 990, 72, 335);
    }
  }

  function clearPreview() {
    canvas.hidden = actions.hidden = true;
    if (download.hasAttribute("href")) URL.revokeObjectURL(download.href);
    download.removeAttribute("href");
    file = null;
  }

  async function render(button) {
    const current = ++version;
    const model = button.dataset.model;
    models.forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
    clearPreview();
    status.textContent = "Gerando imagem…";
    try {
      const monthly = model === "mes";
      const combined = model === "hoje-mes";
      const response = await fetch(monthly || combined ? "/api/boletim_mes" : "/api/clima?post=1", { cache: "no-store" });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (current !== version) return;
      if ((model === "chuva" && data.leitura_de_hoje === false) ||
          (combined && (!data.data_leitura || !data.hora_leitura))) {
        status.textContent = "Aguardando a primeira leitura de hoje para gerar o total de chuva.";
        return;
      }
      const values = {
        "tempo-agora": [data.temp, data.umidade, data.vento_atual, data.chuva_hoje],
        temperatura: [data.temp],
        chuva: [data.chuva_hoje],
        vento: [data.vento_rajada_max],
        mes: [data.chuva_mes],
        "hoje-mes": [data.chuva_hoje, data.chuva_mes],
      };
      const dated = monthly ? data.mes : data.data_leitura && data.hora_leitura;
      if (data.erro || !dated || !values[model].every(Number.isFinite)) {
        status.textContent = monthly ? "Sem dados de chuva neste mês."
          : "Sem leitura completa da estação. Tente novamente mais tarde.";
        return;
      }
      const [image] = await Promise.all([
        loadImage(button.dataset.src),
        (model === "tempo-agora" || model === "temperatura") &&
          document.fonts.load('900 52px "Font Awesome 6 Free"'),
      ]);
      if (current !== version) return;
      drawPost(data, model, image);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
      if (current !== version) return;
      if (!blob) throw new Error();
      const stamp = monthly ? data.mes : data.data_leitura + "-" + data.hora_leitura.replaceAll(":", "");
      download.download = model + "-sao-jose-" + stamp + ".png";
      download.href = URL.createObjectURL(blob);
      file = new File([blob], download.download, { type: blob.type });
      share.hidden = !navigator.share || !navigator.canShare?.({ files: [file] });
      status.textContent = "";
      canvas.hidden = actions.hidden = false;
    } catch {
      if (current === version) status.textContent = "Não foi possível gerar a imagem. Tente novamente.";
    }
  }

  models.forEach((button) => button.addEventListener("click", () => render(button)));
  open.addEventListener("click", () => {
    dialog.showModal();
    render(models[0]);
  });

  share.addEventListener("click", async () => {
    try {
      await navigator.share({ files: [file] });
    } catch (error) {
      if (error.name !== "AbortError") {
        status.textContent = "Não foi possível compartilhar. Use Baixar PNG para salvar a imagem.";
      }
    }
  });

  dialog.addEventListener("close", () => {
    version++;
    clearPreview();
  });
})();
