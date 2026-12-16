(() => {
  const open = document.getElementById("gerar-story");
  const dialog = document.getElementById("story-dialog");
  const schoolLogo = document.getElementById("logo-escola");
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

  function drawSchoolLogo(ctx, x, y) {
    // A base opaca cobre os brasões antigos incorporados aos fundos.
    ctx.save();
    ctx.fillStyle = "white";
    ctx.beginPath();
    ctx.roundRect(x - 103, y - 81, 206, 162, 40);
    ctx.fill();
    const size = 208;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(schoolLogo, x - size / 2, y - size / 2, size, size);
    ctx.restore();
  }

  function drawPost(data, model, image, template) {
    canvas.width = 1080;
    canvas.height = 1920;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    if (template) {
      // Acompanha a borda dourada do rodapé original de Tempo Agora.
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(0, 1712);
      ctx.bezierCurveTo(52, 1675, 107, 1658, 163, 1658);
      ctx.bezierCurveTo(270, 1658, 397, 1724, 570, 1724);
      ctx.bezierCurveTo(775, 1724, 857, 1635, 960, 1635);
      ctx.quadraticCurveTo(1028, 1635, 1080, 1676);
      ctx.lineTo(1080, 1920);
      ctx.lineTo(0, 1920);
      ctx.clip();
      ctx.drawImage(template, 0, 0, canvas.width, canvas.height);
      ctx.restore();
    }
    drawReadings(ctx, data, model);
    drawSchoolLogo(ctx, 952, 1750);
  }

  function drawReadings(ctx, data, model) {
    const currentWeather = model === "tempo-agora";
    const monthly = model === "mes";
    const combined = model === "hoje-mes";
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
    const ice = ["#ffffff", "#f5fbff", "#c2e5ff"];
    const sky = ["#0873cb", "#003e95", "#002356"];
    const heat = ["#ff7200", "#eb3300", "#ae1500"];

    function icon(glyph, x, y, size, color, outline = false) {
      ctx.save();
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.font = '900 ' + size + 'px "Font Awesome 6 Free"';
      if (outline) {
        ctx.strokeStyle = "white";
        ctx.lineWidth = 13;
        ctx.lineJoin = "round";
        ctx.strokeText(glyph, x, y);
      }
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

    function readingCards(readings) {
      readings.forEach(([glyph, name, value, colors], i) => {
        const left = 54 + i * 330;
        plate(left, 1300, 312, 239, 42, ice);
        icon(glyph, left + 156, 1356, 64, colors[0]);
        label(name, left + 156, 1424, 38, 284, navy, false);
        band(left + 12, 1457, 288, 70, 34, colors);
        label(value, left + 156, 1492, 52, 258);
      });
    }

    const metric = (value, unit, decimals = 1) => Number.isFinite(value)
      ? value.toLocaleString("pt-BR", { minimumFractionDigits: decimals, maximumFractionDigits: 1 }) + " " + unit
      : "—";
    let stamp;
    if (monthly) {
      const [year, month] = data.mes.split("-");
      const name = new Date(Number(year), Number(month) - 1, 1)
        .toLocaleString("pt-BR", { month: "long" });
      stamp = name.toUpperCase() + " / " + year;
    } else {
      const date = data.data_leitura.split("-").reverse().join("/");
      const time = data.hora_leitura.slice(0, 5).replace(":", "h");
      stamp = date + "  •  " + time;
    }

    if (currentWeather || model === "temperatura") {
      const heatAlert = data.alertas?.calor === true;
      const coldAlert = data.alertas?.frio === true;
      const alert = heatAlert || coldAlert;
      const degrees = (v) => metric(v, "°C");
      const temperature = degrees(data.temp);
      const feels = "Sensação térmica " + degrees(data.sensacao);
      const title = currentWeather ? "TEMPO AGORA" : alert ? "ALERTA" : "BOLETIM";
      const subject = heatAlert ? "DE CALOR" : coldAlert ? "DE FRIO" : "DE TEMPERATURA";
      const description = [currentWeather ? title : title + " " + subject, stamp, temperature, feels];

      if (currentWeather) {
        banner(522, 515, 854, 156, red, title, 102);
        banner(560, 640, 733, 117, yellow, stamp, 62, navy);
        plate(306, 696, 468, 84, 42, blue);
        label("Vicentina, MS", 540, 737, 46, 398);
      } else {
        banner(510, 515, 720, 156, alert ? red : sky, title, 108);
        banner(560, 640, 856, 117, yellow, subject, 79, navy);
        plate(208, 696, 664, 84, 42, blue);
        label(stamp, 540, 737, 48, 600);
      }

      // A placa central é compartilhada pelo story vertical e pelo post quadrado.
      const x = 65;
      const y = 990;
      plate(x, y, 950, 277, 83, ice);
      icon("\uf2c9", x + 118, y + 138, 166, coldAlert ? "#0055b5" : "#df3300");
      band(x + 217, y + 24, 703, 165, 80, yellow);
      label(temperature, x + 568, y + 106, 149, 614, navy, false);
      label(feels, x + 568, y + 225, 46, 682, navy, false);

      if (currentWeather) {
        const readings = [
          ["\uf043", "Umidade", data.umidade.toLocaleString("pt-BR") + "%", sky],
          ["\uf72e", "Vento", data.vento_atual.toLocaleString("pt-BR") + " km/h", ["#009d89", "#00695d"]],
          ["\uf740", "Chuva no dia", data.chuva_hoje.toLocaleString("pt-BR") + " mm", blue],
        ];
        readingCards(readings);
        readings.forEach(([, name, value]) => description.push(name + " " + value));
      } else {
        const low = "Mín. " + degrees(data.temp_min_dia);
        const high = "Máx. " + degrees(data.temp_max_dia);
        plate(65, 1300, 464, 125, 55, sky);
        plate(551, 1300, 464, 125, 55, heat);
        label(low, 297, 1362, 52, 397);
        label(high, 783, 1362, 52, 397);
        description.push(low, high);
      }
      canvas.setAttribute("aria-label", description.join(", "));
      return;
    }

    const wind = model === "vento";
    const alert = data.alertas?.[model] === true;
    const glyph = wind ? "\uf72e" : "\uf740";

    // O cabeçalho é desenhado sobre o céu, sem nenhuma leitura fixa na foto.
    band(130, 231, 860, 80, 40, blue);
    label("Estação Meteorológica", 609, 269, 55, 696);
    band(364, 305, 398, 68, 34, yellow);
    label("SÃO JOSÉ", 563, 339, 54, 334, navy);
    const weatherIcon = ctx.createLinearGradient(0, 195, 0, 325);
    weatherIcon.addColorStop(0, "#0981da");
    weatherIcon.addColorStop(1, navy);
    icon(glyph, 164, 266, 135, weatherIcon, true);

    const title = monthly ? "ACUMULADO" : combined ? "CHUVA" : alert ? "ALERTA" : "BOLETIM";
    const subject = combined ? "HOJE E NO MÊS" : wind ? "DE VENTO" : "DE CHUVA";
    const subtitle = alert ? subject + " FORTE" : subject;
    banner(510, 515, monthly ? 868 : 724, 156, alert ? red : sky, title, 108);
    banner(560, 640, combined || alert ? 875 : 730, 117, yellow, subtitle, 83, navy);
    plate(200, 696, 680, 84, 42, blue);
    label(stamp, 540, 737, 48, 608);
    const description = [title + " " + subtitle, stamp];

    if (combined) {
      const totals = [
        ["\uf740", "Chuva de hoje", metric(data.chuva_hoje, "mm")],
        ["\uf073", "Total do mês", metric(data.chuva_mes, "mm")],
      ];
      totals.forEach(([symbol, name, value], i) => {
        const left = 54 + i * 497;
        plate(left, 1060, 475, 376, 62, ice);
        icon(symbol, left + 238, 1142, 88, sky[1]);
        label(name, left + 238, 1240, 48, 428, navy, false);
        band(left + 16, 1290, 443, 120, 60, yellow);
        label(value, left + 238, 1350, 89, 400, navy, false);
        description.push(name + " " + value);
      });
    } else {
      const name = monthly ? "Chuva no mês" : wind ? "Rajada máxima do dia" : "Total de hoje";
      const amount = monthly ? metric(data.chuva_mes, "mm")
        : wind ? metric(data.vento_rajada_max, "km/h", 0) : metric(data.chuva_hoje, "mm", 0);
      const y = monthly ? 990 : 1060;
      const height = monthly ? 277 : 350;
      plate(65, y, 950, height, 83, ice);
      icon(glyph, 192, y + height / 2, 148, sky[1]);
      label(name, 643, y + height * .24, 54, 648, navy, false);
      band(303, y + height * .41, 682, height * .5, 80, yellow);
      label(amount, 644, y + height * .66, monthly ? 120 : 149, 614, navy, false);
      description.push(name + " " + amount);

      if (monthly) {
        const records = [
          ["\uf2c7", "Temp. máx.", metric(data.temp_max, "°C"), heat],
          ["\uf2cb", "Temp. mín.", metric(data.temp_min, "°C"), sky],
          ["\uf72e", "Maior rajada", metric(data.rajada_max, "km/h"), ["#009d89", "#00695d"]],
        ];
        readingCards(records);
        records.forEach(([, name, value]) => description.push(name + " " + value));
      }
    }
    canvas.setAttribute("aria-label", description.join(", "));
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
      const templateSrc = dialog.querySelector('[data-model="tempo-agora"]').dataset.src;
      const [image, template] = await Promise.all([
        loadImage(button.dataset.src),
        button.dataset.src !== templateSrc && loadImage(templateSrc),
        schoolLogo.decode(),
        document.fonts.load('900 52px "Font Awesome 6 Free"'),
      ]);
      if (current !== version) return;
      drawPost(data, model, image, template);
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
