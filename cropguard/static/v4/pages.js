/* ============================================================
   CropGuard v4 · 六槽七模块（early2 正式接入）
   01 病害识别与风险评估 | 02 识别记录与跟踪 | 03 知识管理
   04 数据接入与处理 | 05 数据资源与分析 | 06 模型管理与评估 | 07 系统管理

   约束：不改壳层/登录页/app.css；只在本文件内改数据调用与渲染字段。
   约定：只展示真实数据；两维档位由后端给，前端只做文案映射，不参与判定。
   ============================================================ */
(function () {
  "use strict";

  var C = window.CG;
  var state = C.state;
  var esc = C.esc;
  var t = C.t;
  var PAGES = {};
  var S = { file: null, result: null };

  var PAGE_I18N = {
    vi: {
"Fill": "Bổ sung", "View": "Xem", "Show all": "Hiện tất cả", "classes": "lớp",
      "Verification": "Xác minh", "Unverified": "Chưa xác minh", "Coverage across 53 classes": "Độ phủ 53 lớp",
      "Crop, code or symptom": "Cây, mã hoặc triệu chứng", "Add": "Thêm", "Expand all 53 classes": "Mở rộng 53 lớp",
      "Verified on": "Xác minh lúc", "Action": "Thao tác", "Updated": "Cập nhật",
      "Records": "Hồ sơ", "Knowledge coverage": "Độ phủ kiến thức", "Datasets": "Bộ dữ liệu",
      "Data quality": "Chất lượng dữ liệu", "Processing runs": "Lần xử lý", "Service": "Dịch vụ",
      "Suggested entries": "Loại đề xuất bổ sung", "Search": "Tìm kiếm", "Filter": "Lọc",
      "Crop": "Cây trồng", "Time": "Thời gian", "Query": "Truy vấn", "Open workbench": "Mở bảng xử lý",
      "Not identified": "Chưa nhận diện", "Healthy": "Khỏe mạnh", "Forecast": "Dự báo",
      "Insufficient": "Thiếu dữ liệu", "Crossed": "Đã vượt ngưỡng", "Image": "Ảnh",
      "Disease": "Bệnh", "Conclusion": "Kết luận", "Current / threshold": "Hiện tại / ngưỡng",
      "Stage": "Giai đoạn", "Actions": "Hành động", "Name": "Tên", "Cases": "Ca",
      "Symptom": "Triệu chứng", "Management": "Quản lý", "Source": "Nguồn",
      "Verified": "Đã xác minh", "Advice": "Khuyến nghị", "All": "Tất cả",
      "Total": "Tổng", "Status": "Trạng thái", "Open records": "Mở hồ sơ"
    },
    th: {
"Fill": "เติมข้อมูล", "View": "ดู", "Show all": "แสดงทั้งหมด", "classes": "ประเภท",
      "Verification": "การตรวจสอบ", "Unverified": "ยังไม่ตรวจสอบ", "Coverage across 53 classes": "ความครอบคลุม 53 ประเภท",
      "Crop, code or symptom": "พืช รหัส หรืออาการ", "Add": "เพิ่ม", "Expand all 53 classes": "ขยายทั้ง 53 ประเภท",
      "Verified on": "ตรวจสอบเมื่อ", "Action": "การดำเนินการ", "Updated": "อัปเดต",
      "Records": "บันทึก", "Knowledge coverage": "ความครอบคลุมองค์ความรู้", "Datasets": "ชุดข้อมูล",
      "Data quality": "คุณภาพข้อมูล", "Processing runs": "รอบประมวลผล", "Service": "บริการ",
      "Suggested entries": "ประเภทที่แนะนำให้เพิ่ม", "Search": "ค้นหา", "Filter": "กรอง",
      "Crop": "พืช", "Time": "เวลา", "Query": "ค้นหา", "Open workbench": "เปิดหน้าทำงาน",
      "Not identified": "ยังไม่ระบุ", "Healthy": "สุขภาพดี", "Forecast": "พยากรณ์",
      "Insufficient": "ข้อมูลไม่พอ", "Crossed": "เกินเกณฑ์แล้ว", "Image": "ภาพ",
      "Disease": "โรค", "Conclusion": "ข้อสรุป", "Current / threshold": "ปัจจุบัน / เกณฑ์",
      "Stage": "ระยะ", "Actions": "การจัดการ", "Name": "ชื่อ", "Cases": "เคส",
      "Symptom": "อาการ", "Management": "การจัดการ", "Source": "แหล่งที่มา",
      "Verified": "ตรวจสอบแล้ว", "Advice": "คำแนะนำ", "All": "ทั้งหมด",
      "Total": "รวม", "Status": "สถานะ", "Open records": "เปิดบันทึก"
    },
    id: {
"Fill": "Lengkapi", "View": "Lihat", "Show all": "Tampilkan semua", "classes": "kelas",
      "Verification": "Verifikasi", "Unverified": "Belum diverifikasi", "Coverage across 53 classes": "Cakupan 53 kelas",
      "Crop, code or symptom": "Tanaman, kode, atau gejala", "Add": "Tambah", "Expand all 53 classes": "Buka semua 53 kelas",
      "Verified on": "Diverifikasi pada", "Action": "Tindakan", "Updated": "Diperbarui",
      "Records": "Catatan", "Knowledge coverage": "Cakupan pengetahuan", "Datasets": "Kumpulan data",
      "Data quality": "Kualitas data", "Processing runs": "Proses", "Service": "Layanan",
      "Suggested entries": "Jenis yang disarankan", "Search": "Cari", "Filter": "Saring",
      "Crop": "Tanaman", "Time": "Waktu", "Query": "Kueri", "Open workbench": "Buka meja kerja",
      "Not identified": "Belum teridentifikasi", "Healthy": "Sehat", "Forecast": "Prakiraan",
      "Insufficient": "Data kurang", "Crossed": "Melewati ambang", "Image": "Gambar",
      "Disease": "Penyakit", "Conclusion": "Kesimpulan", "Current / threshold": "Saat ini / ambang",
      "Stage": "Tahap", "Actions": "Tindakan", "Name": "Nama", "Cases": "Kasus",
      "Symptom": "Gejala", "Management": "Pengelolaan", "Source": "Sumber",
      "Verified": "Terverifikasi", "Advice": "Saran", "All": "Semua",
      "Total": "Total", "Status": "Status", "Open records": "Buka catatan"
    },
    ms: {
"Fill": "Lengkapkan", "View": "Lihat", "Show all": "Tunjuk semua", "classes": "kelas",
      "Verification": "Pengesahan", "Unverified": "Belum disahkan", "Coverage across 53 classes": "Liputan 53 kelas",
      "Crop, code or symptom": "Tanaman, kod atau gejala", "Add": "Tambah", "Expand all 53 classes": "Buka semua 53 kelas",
      "Verified on": "Disahkan pada", "Action": "Tindakan", "Updated": "Dikemas kini",
      "Records": "Rekod", "Knowledge coverage": "Liputan pengetahuan", "Datasets": "Set data",
      "Data quality": "Kualiti data", "Processing runs": "Proses", "Service": "Perkhidmatan",
      "Suggested entries": "Jenis yang disyorkan", "Search": "Cari", "Filter": "Tapis",
      "Crop": "Tanaman", "Time": "Masa", "Query": "Pertanyaan", "Open workbench": "Buka meja kerja",
      "Not identified": "Belum dikenal pasti", "Healthy": "Sihat", "Forecast": "Ramalan",
      "Insufficient": "Data tidak cukup", "Crossed": "Melebihi ambang", "Image": "Imej",
      "Disease": "Penyakit", "Conclusion": "Kesimpulan", "Current / threshold": "Semasa / ambang",
      "Stage": "Peringkat", "Actions": "Tindakan", "Name": "Nama", "Cases": "Kes",
      "Symptom": "Gejala", "Management": "Pengurusan", "Source": "Sumber",
      "Verified": "Disahkan", "Advice": "Nasihat", "All": "Semua",
      "Total": "Jumlah", "Status": "Status", "Open records": "Buka rekod"
    }
  };
  var EN2KEY = null;
  function L(zh, en) {
    if (state.lang === "zh") return zh;
    if (state.lang === "en") return en;
    var d = PAGE_I18N[state.lang];
    if (d && d[en]) return d[en];
    // 复用 i18n.js 的完整词表：英文原文反查 key，再取当前语言。
    var pack = window.CG_I18N || {};
    if (!EN2KEY) {
      EN2KEY = {};
      Object.keys(pack.en || {}).forEach(function (k) { EN2KEY[pack.en[k]] = k; });
    }
    var key = EN2KEY[en];
    if (key && pack[state.lang] && pack[state.lang][key]) return pack[state.lang][key];
    return en;
  }

  /* ---------------- 基础工具 ---------------- */
  function pageHead(title, sub) {
    // 统一页面头已按用户要求移除；保留空返回，避免改动各页装配逻辑。
    return "";
  }
  function panel(title, body, sub) {
    return '<section class="panel"><div class="panel-hd"><h2>' + esc(title) + "</h2>" +
      (sub ? '<span class="sub">' + sub + "</span>" : "") + '</div><div class="panel-bd">' +
      body + "</div></section>";
  }
  function kv(k, v) { return '<div class="kv"><span>' + esc(k) + "</span><b>" + v + "</b></div>"; }
  function fmt(v, d) { return v == null || !isFinite(v) ? "—" : Number(v).toFixed(d); }
  function timeStr(s) { return s ? String(s).replace("T", " ").slice(0, 16) : "—"; }
  function addDays(base, days) {
    if (base == null || days == null) return "";
    var t = new Date(String(base).replace(" ", "T")).getTime();
    if (!isFinite(t)) return "";
    var d = new Date(t + Number(days) * 86400000);
    var mm = String(d.getMonth() + 1), dd = String(d.getDate());
    return d.getFullYear() + "-" + (mm.length < 2 ? "0" + mm : mm) + "-" + (dd.length < 2 ? "0" + dd : dd);
  }
  function qs(params) {
    return Object.keys(params).filter(function (k) { return params[k] != null && params[k] !== ""; })
      .map(function (k) { return encodeURIComponent(k) + "=" + encodeURIComponent(params[k]); }).join("&");
  }
  function opt(list, value) {
    return list.map(function (o) {
      return '<option value="' + esc(o.v) + '"' +
        (String(o.v) === String(value == null ? "" : value) ? " selected" : "") + ">" + esc(o.t) + "</option>";
    }).join("");
  }
  function field(label, id, options, value) {
    return '<label class="field"><span>' + esc(label) + '</span><select class="select" id="' + id + '">' +
      opt(options, value) + "</select></label>";
  }
  function inp(label, id, type, value, ph) {
    return '<label class="field"><span>' + esc(label) + '</span><input class="inp" id="' + id +
      '" type="' + (type || "text") + '"' + (value ? ' value="' + esc(value) + '"' : "") +
      (ph ? ' placeholder="' + esc(ph) + '"' : "") + "></label>";
  }
  function needAdmin() {
    if (state.role === "admin") return true;
    location.hash = "#/diagnose";
    return false;
  }
  function cropLabel(c) { return C.cropLabel(c); }
  function packClasses(p) {
    try {
      var q = JSON.parse(p.quality_json || "{}");
      if (q.class_count_in_scope != null) return q.class_count_in_scope;
      if (q.class_dist) return Object.keys(q.class_dist).length;
    } catch (e) { /* ignore */ }
    return null;
  }
  function bandLabel(b) {
    return { high: L("高", "High"), medium: L("中", "Medium"), low: L("低", "Low") }[b] || b || "—";
  }
  function cropScope(c) {
    if (c === "both") return L("水稻 + 榴莲", "Rice + Durian");
    if (c === "all") return L("全部作物", "All crops");
    return cropLabel(c);
  }

  /* ---------------- 档位映射（只翻译，不判定） ---------------- */
  var STATE_BAND = {
    healthy: ["健康", "Healthy", "soft"],
    mild: ["轻度", "Mild", "watch"],
    moderate: ["中度", "Moderate", "warning"],
    severe: ["重度", "Severe", "urgent"],
    unknown: ["无法判断", "Undetermined", "none"]
  };
  var RISK_BAND = {
    low: ["低风险", "Low", "soft"],
    attention: ["需关注", "Watch", "warning"],
    high: ["较高风险", "High", "urgent"],
    unassessable: ["无法评估", "Not assessed", "none"]
  };
  var CONF_BAND = {
    high: ["高", "High", "soft"],
    medium: ["中", "Medium", "watch"],
    unknown: ["无法判断", "Undetermined", "none"]
  };
  function bandBadge(table, key) {
    var m = table[key] || table.unknown || table.unassessable || ["—", "—", "none"];
    return C.badge(m[2], L(m[0], m[1]));
  }
  function stateBadge(v) { return bandBadge(STATE_BAND, v); }
  function riskBadge(v) { return bandBadge(RISK_BAND, v); }
  // 02 列表/详情仍按 V4 规格展示综合风险档；01 图表不再使用。
  function futureRiskBadge(r) { return riskBadge((r || {}).risk_band); }
  function confBadge(v) { return bandBadge(CONF_BAND, v); }
  function stateText(v) { var m = STATE_BAND[v] || STATE_BAND.unknown; return L(m[0], m[1]); }
  function riskText(v) { var m = RISK_BAND[v] || RISK_BAND.unassessable; return L(m[0], m[1]); }

  var REASON_TEXT = {
    low_confidence: ["识别可信度不足", "Identification confidence too low"],
    unknown_class: ["该病种当前不在可预警范围内", "This disease is not in the warnable set"],
    no_params: ["该作物暂无严重度模型", "No severity model for this crop"],
    weather_unavailable: ["未取得当地气象数据", "Local weather data unavailable"],
    stale_weather: ["气象数据已过期", "Weather data is stale"],
    no_threshold: ["该病种暂无关注阈值", "No attention threshold for this disease"],
    image_quality: ["图片分辨率不足（短边小于 224 像素）", "Image resolution below 224 px"],
    historical_capture: ["照片拍摄日期早于今天，无法用当前天气代表拍摄时的天气",
      "The photo was taken before today; current weather cannot represent conditions at capture time"],
    NO_GEO: ["缺少地点", "Missing location"],
    NO_S0: ["这张图算不出严重度", "Severity could not be computed"],
    NO_THETA: ["该病还没有判定线", "No decision threshold for this disease"],
    NO_MODEL: ["该病没有可用预测模型", "No forecast model for this disease"],
    NO_P_STAR: ["模型没有给出概率", "Model returned no probability"],
    BAD_IMAGE: ["图片无法解码或太小", "Image cannot be decoded or is too small"],
    LEGACY: ["旧数据，未走新链路", "Legacy record; pipeline not applied"]
  };
  function reasonText(code) {
    var m = REASON_TEXT[code];
    return m ? L(m[0], m[1]) : L("依据不足", "Insufficient evidence");
  }
  function triageText(v) {
    return { auto: L("可信", "Trusted"), review: L("建议复核", "Review suggested"),
             reject: L("无法判断", "Undetermined") }[v] || L("无法判断", "Undetermined");
  }
  function captureSourceText(v) {
    return { user: L("用户确认", "user-confirmed"), exif: L("图片 EXIF", "EXIF"),
             assumed: L("按上传时间估算", "estimated from upload") }[v] || L("来源未记录", "source not recorded");
  }
  function diseaseCell(r) {
    var name = r.disease_name || "";
    if (name && name !== r.disease_class) return esc(name);
    return '<span class="mono">' + esc(r.disease_class || "—") + "</span> " +
      '<span class="tag">' + esc(L("中文名待补", "Chinese name pending")) + "</span>";
  }

  /* ============================================================ 01 病害识别与早期预警 */
  PAGES.diagnose = async function (main, params) {
    main.innerHTML =
      '<div class="dx-page">' +
        '<div class="dx-grid">' +
          '<section class="dx-card dx-input">' +
            '<header class="dx-card-hd"><div>' +
            '<h2>' + esc(L("图片识别", "Image input")) + "</h2></div></header>" +
            '<div class="dx-drop" id="dgDrop" tabindex="0" role="button" aria-label="' +
            esc(L("上传病害图片", "Upload leaf image")) + '">' +
              '<input type="file" id="dgFile" accept="image/*" hidden>' +
              '<div id="dgDropBody"></div>' +
            "</div>" +
            '<div class="dx-form">' +
              '<label class="dx-field"><span>' + esc(L("诊断地点", "Location")) + '</span>' +
                '<div class="dx-selects">' +
                  '<select id="dgCountry" aria-label="' + esc(L("国家或地区", "Country or region")) + '">' +
                  opt(countryOpts(), "") + "</select>" +
                  '<select id="dgProv" aria-label="' + esc(L("省/府/州", "Province")) + '" disabled>' +
                  '<option value="">' + esc(L("先选国家/地区", "Select country first")) + "</option></select>" +
                "</div>" +
              "</label>" +
              '<details class="dx-coords"><summary>' + esc(L("精确坐标（可选）", "Exact coordinates (optional)")) + "</summary>" +
                '<div class="dx-coords-grid">' +
                  '<input id="dgLat" type="number" step="0.0001" placeholder="' + esc(L("纬度", "Latitude")) + '">' +
                  '<input id="dgLon" type="number" step="0.0001" placeholder="' + esc(L("经度", "Longitude")) + '">' +
                "</div></details>" +
              '<div class="dx-row2">' +
                '<label class="dx-field dx-date"><span>' + esc(L("拍摄日期", "Capture date")) + '</span>' +
                  '<input id="dgDate" type="date"></label>' +
                '<div class="dx-auto"><span>' + esc(L("作物识别", "Crop")) + "</span>" +
                  '<b id="dgCropAuto">' + esc(L("自动识别作物种类", "Automatic crop detection")) + "</b></div>" +
              "</div>" +
            "</div>" +
            '<button class="btn primary dx-submit" id="dgBtn" disabled>' +
            esc(L("开始识别", "Start diagnosis")) + "</button>" +
            '<button class="btn primary dx-submit mt8" id="dgAnalyze" disabled>' +
            esc(L("智能分析", "Intelligent analysis")) + "</button>" +
          "</section>" +
          '<section class="dx-card dx-output">' +
            '<header class="dx-card-hd"><div>' +
            '<h2>' + esc(L("识别与预警概览", "Identification and warning")) + "</h2></div></header>" +
            '<div id="dgResult" class="dx-result">' + diagnoseEmpty() + "</div>" +
          "</section>" +
        "</div>" +
      "</div>";

    var fileEl = document.getElementById("dgFile");
    var drop = document.getElementById("dgDrop");
    var body = document.getElementById("dgDropBody");
    var btn = document.getElementById("dgBtn");
    var cSel = document.getElementById("dgCountry");
    var pSel = document.getElementById("dgProv");
    var latEl = document.getElementById("dgLat");
    var lonEl = document.getElementById("dgLon");
    var dateEl = document.getElementById("dgDate");
    var analyzeBtn = document.getElementById("dgAnalyze");
    if (dateEl) {
      var _today = new Date().toISOString().slice(0, 10);
      dateEl.max = _today;
      if (!dateEl.value) dateEl.value = _today;  // 默认今天，手动可改；不读 EXIF
    }

    function preview() {
      if (!body) return;
      if (!S.file) {
        body.innerHTML =
          '<div class="dx-drop-empty"><div class="dx-drop-icon">' +
          '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M4 16v3h16v-3"/><path d="M12 4v9"/><path d="m8 8 4-4 4 4"/></svg>' +
          "</div><b>" + esc(L("上传病害图片", "Upload a leaf image")) + "</b>" +
          "<span>" + esc(L("点击或拖拽图片到此处", "Click or drag an image here")) + "</span></div>";
        return;
      }
      body.innerHTML =
        '<img src="' + esc(S.fileUrl || "") + '" alt="' + esc(L("待识别叶片", "Leaf to diagnose")) + '">' +
        '<div class="dx-drop-file"><span>' + esc(S.file.name) + " · " +
        (S.file.size / 1024 / 1024).toFixed(2) + " MB</span>" +
        '<button type="button" id="dgRemove">' + esc(L("移除", "Remove")) + "</button></div>";
      var rm = document.getElementById("dgRemove");
      if (rm) rm.onclick = function (ev) {
        ev.stopPropagation();
        S.file = null;
        if (S.fileUrl) { try { URL.revokeObjectURL(S.fileUrl); } catch (e) { /* ignore */ } }
        S.fileUrl = null;
        fileEl.value = "";
        btn.disabled = true;
        preview();
      };
    }

    function setFile(f) {
      if (!f) return;
      if (!/^image\//.test(f.type || "")) {
        if (typeof C.toast === "function") C.toast(L("请选择图片文件", "Please choose an image"), true);
        return;
      }
      if (S.fileUrl) { try { URL.revokeObjectURL(S.fileUrl); } catch (e) { /* ignore */ } }
      S.file = f;
      S.fileUrl = URL.createObjectURL(f);
      S.result = null;
      btn.disabled = false;
      preview();
      var box = document.getElementById("dgResult");
      if (box) box.innerHTML = diagnoseEmpty();
      var stamp = document.getElementById("dgStamp");
      if (stamp) stamp.textContent = L("图片已选，等待识别", "Image selected");
      if (analyzeBtn) analyzeBtn.disabled = true;
    }

    cSel.onchange = function () {
      if (!cSel.value) {
        pSel.innerHTML = '<option value="">' + esc(L("先选国家/地区", "Select country first")) + "</option>";
        pSel.disabled = true;
        latEl.value = "";
        lonEl.value = "";
        return;
      }
      pSel.disabled = false;
      var opts = provinceOpts(cSel.value).slice(1);
      pSel.innerHTML = opt(opts, opts.length ? opts[0].v : "");
      var cap = opts.length ? findDivision(opts[0].v) : null;
      latEl.value = cap && cap.lat != null ? cap.lat : "";
      lonEl.value = cap && cap.lon != null ? cap.lon : "";
    };
    pSel.onchange = function () {
      var d = findDivision(pSel.value);
      if (d) { latEl.value = d.lat; lonEl.value = d.lon; }
    };
    fileEl.onchange = function () { if (fileEl.files.length) setFile(fileEl.files[0]); };
    drop.onclick = function (ev) {
      if (ev.target && ev.target.id === "dgRemove") return;
      fileEl.click();
    };
    drop.onkeydown = function (ev) {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); fileEl.click(); }
    };
    ["dragenter", "dragover"].forEach(function (n) {
      drop.addEventListener(n, function (ev) { ev.preventDefault(); drop.classList.add("drag"); });
    });
    ["dragleave", "drop"].forEach(function (n) {
      drop.addEventListener(n, function (ev) { ev.preventDefault(); drop.classList.remove("drag"); });
    });
    drop.addEventListener("drop", function (ev) {
      var f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
      if (f) setFile(f);
    });
    btn.onclick = function () { runDiagnose(); };
    if (analyzeBtn) analyzeBtn.onclick = function () { if (S.result) openAnalysis(S.result); };
    preview();
    if (S.result) renderResult(S.result);
    // 从识别记录进入：只显示这一条病例的工作台，不重复上传表单
    if (params && params.case) {
      var page = main.querySelector(".dx-page");
      if (page) page.classList.add("dx-case-mode");
      var out = document.getElementById("dgResult");
      if (out) {
        out.innerHTML = '<div id="wxRoot" class="wx-root"></div>' +
          '<div class="dx-result-actions"><button class="btn ghost" id="dgBackCases">' +
          esc(L("返回识别记录", "Back to records")) + "</button></div>";
        document.getElementById("dgBackCases").onclick = function () { location.hash = "#/cases"; };
        renderWarning({ case_id: params.case });
      }
    }
  };

  function diagnoseEmpty() {
    return '<div class="dx-empty"><div class="dx-empty-ring">' +
      '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"><path d="M5 19c0-8 4-13 14-14 1 10-4 15-11 15"/><path d="M5 19c2-5 5-8 10-10"/></svg>' +
      "</div><b>" + esc(L("等待识别", "Waiting for a diagnosis")) + "</b></div>";
  }

  function countryOpts() {
    var arr = (state.meta && state.meta.divisions) || [];
    var seen = {}, out = [{ v: "", t: L("未选择", "Not selected") }];
    arr.forEach(function (d) {
      if (seen[d.iso2]) return;
      seen[d.iso2] = 1;
      out.push({ v: d.iso2, t: state.lang === "zh" ? d.country_zh : d.iso2 });
    });
    return out;
  }
  function provinceOpts(iso2) {
    var arr = ((state.meta && state.meta.divisions) || []).filter(function (d) {
      return !iso2 || d.iso2 === iso2;
    });
    return arr.map(function (d) {
      return { v: d.iso2 + "|" + d.admin1_zh,
               t: state.lang === "zh" ? d.admin1_zh : (d.admin1_en || d.admin1_zh) };
    });
  }
  function findDivision(key) {
    var parts = String(key || "").split("|");
    if (parts.length < 2) return null;
    var arr = (state.meta && state.meta.divisions) || [];
    for (var i = 0; i < arr.length; i++) {
      if (arr[i].iso2 === parts[0] && arr[i].admin1_zh === parts[1]) return arr[i];
    }
    return null;
  }

  async function runDiagnose() {
    if (!S.file) return;
    var box = document.getElementById("dgResult");
    var btn = document.getElementById("dgBtn");
    var analyzeBtn = document.getElementById("dgAnalyze");
    if (box) box.innerHTML = C.loading(L("识别与推演中，约需数秒", "Analysing and projecting"));
    if (btn) { btn.disabled = true; btn.textContent = L("识别与推演中…", "Analysing…"); }
    if (analyzeBtn) analyzeBtn.disabled = true;
    var cSel = document.getElementById("dgCountry");
    var d = findDivision(document.getElementById("dgProv").value);
    if (!d && cSel && cSel.value) {
      var first = ((state.meta && state.meta.divisions) || []).filter(function (x) {
        return x.iso2 === cSel.value;
      })[0];
      d = first || null;
    }
    var fd = new FormData();
    fd.append("file", S.file);
    fd.append("capture_date", document.getElementById("dgDate").value || "");
    var lat = document.getElementById("dgLat").value;
    var lon = document.getElementById("dgLon").value;
    if (lat && lon) {
      fd.append("lat", lat);
      fd.append("lon", lon);
      fd.append("place_name", d ? d.country_zh + " · " + d.admin1_zh : lat + "," + lon);
    } else if (d) {
      // 选了国家但没选省：用该国第一个行政区（首都）气候
      if (d.lat != null && d.lon != null) {
        fd.append("lat", d.lat);
        fd.append("lon", d.lon);
      }
      fd.append("place_name", d.country_zh + " · " + d.admin1_zh);
    }
    // 没选地点时后端按河内（默认首都）气候估算，不再要求勾选默认地点。
    try {
      var saved = await C.post("/api/e2/diagnose", fd);
      // 回读落库记录：拿到逐日天气、版本字段与时间来源，保证页面与记录一致
      var r = saved;
      try {
        var full = await C.get("/api/e2/diagnoses/" + encodeURIComponent(saved.id));
        // POST 已带 v10 的 multilabel / recognition_model_version；GET 只补天气与风险，
        // 这里合并而不是覆盖，避免回读时丢掉未落库字段。
        r = Object.assign({}, saved, full);
      } catch (e2) { r = saved; }
      S.result = r;
      renderResult(r);
    } catch (e) {
      if (box) box.innerHTML = C.errorBox(e.message || L("识别失败", "Diagnosis failed"));
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = L("开始识别", "Start diagnosis"); }
    }
  }

  function diseaseTitle(r) {
    var name = r.disease_name || "";
    if (name && name !== r.disease_class) return esc(name);
    return '<span class="mono">' + esc(r.disease_class || "—") + "</span> " +
      '<span class="tag">' + esc(L("中文名待补", "Chinese name pending")) + "</span>";
  }

  // 未达可靠识别条件：候选类别只留在内部，页面不展示任何派生结论
  function isUnreliable(r) {
    if (!r) return true;
    var cls = String(r.disease_class || "");
    if (!cls || cls === "unknown") return true;
    // 只有 auto + high 才算病种确认；review / reject / 字段缺失一律不把候选当确诊
    if (r.triage !== "auto") return true;
    if (r.confidence_band !== "high") return true;
    // unknown_class 只代表病种不在可预警类别，不代表识别失败
    if (r.state_band === "unknown" && r.state_reason === "low_confidence") return true;
    return false;
  }

  function failureHtml() {
    return '<div class="dx-fail">' +
      '<div class="dx-fail-status"><span class="dx-label">' + esc(L("图片识别结果", "Image result")) + "</span>" +
      "<b>" + esc(L("状态：识别未成功", "Status: recognition failed")) + "</b></div>" +
      "<h3>" + esc(L("暂时无法确认病害类型", "Disease type cannot be confirmed")) + "</h3>" +
      '<p class="dx-fail-note">' + esc(L("当前图片未能满足可靠识别条件，暂时无法确定具体病害。",
        "This image does not meet the reliability threshold; the disease cannot be determined.")) + "</p>" +
      '<div class="dx-fail-block"><h5>' + esc(L("建议重新拍摄", "Retake the photo")) + "</h5><ol>" +
      "<li>" + esc(L("对准出现异常的叶片或部位，拍摄清晰近照。",
        "Focus on the affected leaf or part and take a clear close-up.")) + "</li>" +
      "<li>" + esc(L("尽量让异常区域和周围组织同时出现在画面中。",
        "Keep both the affected area and surrounding tissue in frame.")) + "</li>" +
      "<li>" + esc(L("避免画面模糊、逆光和拍摄距离过远。",
        "Avoid blur, backlighting and shooting from too far away.")) + "</li>" +
      "</ol></div>" +
      '<div class="dx-fail-block"><h5>' + esc(L("当前识别结果", "Current result")) + "</h5>" +
      '<div class="dx-fail-row"><span>' + esc(L("病害类型", "Disease")) + "</span><b>" +
      esc(L("暂无法确认", "Not confirmed")) + "</b></div>" +
      '<div class="dx-fail-row"><span>' + esc(L("病害严重程度", "Severity")) + "</span><b>" +
      esc(L("暂不评估", "Not assessed")) + "</b></div>" +
      '<div class="dx-fail-row"><span>' + esc(L("未来发展预测", "Future prediction")) + "</span><b>" +
      esc(L("暂不可用", "Unavailable")) + "</b></div></div>" +
      '<div class="dx-fail-actions"><span>' + esc(L("主要操作：重新上传图片。", "Next step: upload a new image.")) + "</span>" +
      '<button class="btn primary" id="dgRetry">' + esc(L("重新上传图片", "Upload a new image")) + "</button></div>" +
      "</div>";
  }

  function renderResult(r) {
    var box = document.getElementById("dgResult");
    if (!box || !r) return;
    function againReset() {
      S.result = null;
      var b = document.getElementById("dgResult");
      if (b) b.innerHTML = diagnoseEmpty();
      var ab = document.getElementById("dgAnalyze");
      if (ab) ab.disabled = true;
      var ca = document.getElementById("dgCropAuto");
      if (ca) ca.textContent = L("自动识别作物种类", "Automatic crop detection");
    }
    if (isUnreliable(r)) {
      var risk = r.risk || null;
    // 诊断响应把逐日气象存为 JSON 字符串；转成数组供图表 tooltip 与逐日弹窗使用
    if (!r.weather_days && r.weather_days_json) {
      try { r.weather_days = JSON.parse(r.weather_days_json); }
      catch (e) { r.weather_days = []; }
    }
    var cropAuto = document.getElementById("dgCropAuto");
    if (cropAuto) cropAuto.textContent = L("已识别：", "Detected: ") + cropLabel(r.crop);

    var h = '<div class="dx-overview">' +
      '<div class="dx-id"><div><span class="dx-label">' + esc(L("识别结果", "Identification")) + "</span>" +
      "<h3>" + diseaseTitle(r) + "</h3></div>" +
      '<div class="dx-conf"><span class="dx-label">' + esc(L("识别置信度", "Confidence")) + "</span>" +
      "<div>" + confBadge(r.confidence_band) + "</div></div></div>";

    var metrics = "";
    if (r.lesion_count != null) metrics += "<span>" + esc(L("病斑 ", "Lesions ")) + esc(r.lesion_count) + esc(L(" 个", "")) + "</span>";
    if (r.lad != null) metrics += "<span>" + esc(L("面积占比 ", "Area share ")) + (Number(r.lad) * 100).toFixed(2) + "%</span>";
    h += '<div class="dx-current"><div class="dx-current-row"><div class="dx-state-line">' +
      '<span class="dx-label">' + esc(L("当前病害状态", "Current state")) + "</span>" +
      '<b class="dx-state ' + esc(r.state_band || "unknown") + '">' + esc(stateText(r.state_band)) + "</b></div>" +
      (metrics ? '<div class="dx-metrics">' + metrics + "</div>" : "") + "</div>" +
      (r.state_band === "unknown" && r.state_reason
        ? '<div class="dx-warn">' + esc(L("无法判断原因：", "Why undetermined: ") + reasonText(r.state_reason)) + "</div>" : "") +
      "</div>";

    if (r.case_id) {
        // §5.4/§5.1：低置信、拒识也是 insufficient，页面仍只吃 /warning（先重拍，不画概率）
        box.innerHTML = '<div id="wxRoot" class="wx-root"></div>' +
          '<div class="dx-result-actions"><button class="btn ghost" id="dgAgain">' +
          esc(L("再识别一张", "Analyse another")) + "</button></div>";
        renderWarning(r);
        var retryCase = document.getElementById("dgAgain");
        if (retryCase) retryCase.onclick = againReset;
        var ab1 = document.getElementById("dgAnalyze");
        if (ab1) ab1.disabled = true;
        var cropAuto1 = document.getElementById("dgCropAuto");
        if (cropAuto1) cropAuto1.textContent = L("未确认", "Not confirmed");
        return;
      }
      // 没有 case（流水线关闭）才回退旧失败页
      box.innerHTML = failureHtml();
      var retry = document.getElementById("dgRetry");
      if (retry) retry.onclick = function () {
        var f = document.getElementById("dgFile");
        if (f) f.click();
      };
      var ab0 = document.getElementById("dgAnalyze");
      if (ab0) ab0.disabled = true;
      var cropAuto0 = document.getElementById("dgCropAuto");
      if (cropAuto0) cropAuto0.textContent = L("未确认", "Not confirmed");
      return;
    }
    var risk = r.risk || null;
    // 诊断响应把逐日气象存为 JSON 字符串；转成数组供图表 tooltip 与逐日弹窗使用
    if (!r.weather_days && r.weather_days_json) {
      try { r.weather_days = JSON.parse(r.weather_days_json); }
      catch (e) { r.weather_days = []; }
    }
    var cropAuto = document.getElementById("dgCropAuto");
    if (cropAuto) cropAuto.textContent = L("已识别：", "Detected: ") + cropLabel(r.crop);

    var h = '<div class="dx-overview">' +
      '<div class="dx-id"><div><span class="dx-label">' + esc(L("识别结果", "Identification")) + "</span>" +
      "<h3>" + diseaseTitle(r) + "</h3></div>" +
      '<div class="dx-conf"><span class="dx-label">' + esc(L("识别置信度", "Confidence")) + "</span>" +
      "<div>" + confBadge(r.confidence_band) + "</div></div></div>";

    var metrics = "";
    if (r.lesion_count != null) metrics += "<span>" + esc(L("病斑 ", "Lesions ")) + esc(r.lesion_count) + esc(L(" 个", "")) + "</span>";
    if (r.lad != null) metrics += "<span>" + esc(L("面积占比 ", "Area share ")) + (Number(r.lad) * 100).toFixed(2) + "%</span>";
    h += '<div class="dx-current"><div class="dx-current-row"><div class="dx-state-line">' +
      '<span class="dx-label">' + esc(L("当前病害状态", "Current state")) + "</span>" +
      '<b class="dx-state ' + esc(r.state_band || "unknown") + '">' + esc(stateText(r.state_band)) + "</b></div>" +
      (metrics ? '<div class="dx-metrics">' + metrics + "</div>" : "") + "</div>" +
      (r.state_band === "unknown" && r.state_reason
        ? '<div class="dx-warn">' + esc(L("无法判断原因：", "Why undetermined: ") + reasonText(r.state_reason)) + "</div>" : "") +
      "</div>";

    if (r.case_id) {
      // T3/T4：工作台只吃 /warning；没有 case（流水线关闭）就没有第二套结论
      h += '<div id="wxRoot" class="wx-root"></div>';
    }

    var warns = [];
    if (risk && risk.quality_warning) {
      warns.push(L("图片短边小于 224 像素，识别与状态结果的可靠性下降，建议用更高分辨率原图复核。",
        "Image short side is below 224 px; reliability is reduced. Re-check with a higher-resolution image."));
    }
    if (warns.length) {
      h += '<div class="dx-warnings">' + warns.map(function (x) {
        return '<div class="dx-warn">' + esc(x) + "</div>";
      }).join("") + "</div>";
    }

    h += '<div class="dx-result-actions"><button class="btn ghost" id="dgAgain">' +
      esc(L("再识别一张", "Analyse another")) + "</button></div></div>";
    box.innerHTML = h;
    bindChartTips(box);
    mountForecastCurve(box);
    if (r.case_id) renderWarning(r);

    var again = document.getElementById("dgAgain");
    if (again) again.onclick = againReset;
    var wx = document.getElementById("dgWxBtn");
    if (wx) wx.onclick = function () { openWeatherModal(r); };
    var ab = document.getElementById("dgAnalyze");
    if (ab) { ab.disabled = false; ab.onclick = function () { openAnalysis(r); }; }
  }

  function horizonDays(risk) {
    if (!risk) return null;
    if (risk.projection_horizon_days) return Number(risk.projection_horizon_days);
    var c = risk.s_curve || [];
    return c.length > 1 ? c.length - 1 : null;
  }

  // 图表只区分 5 种展示情形，不产出新的业务结论（八态判定仍归后端）。
  function chartState(r, risk) {
    if (r && r.state_band === "healthy") return "healthy";
    if (r && r.triage === "reject") return "reject";
    if (!risk || !risk.ok) return "unavailable";
    var th = Number(risk.theta);
    var s0 = risk.s0 != null ? Number(risk.s0) : NaN;
    if (isFinite(th) && th > 0 && isFinite(s0) && s0 >= th - 1e-9) return "at_threshold";
    var curve = risk.s_curve || [];
    if (curve.length < 2 || risk.level_basis === "state_only") return "state_only";
    if (risk.crossed) {
      return (risk.day != null && risk.day > 0) ? "crossing" : "unavailable";
    }
    return "no_crossing";
  }

  var CHART_BADGE = {
    healthy: ["未检出目标病害", "No target disease", "soft"],
    reject: ["识别不可信", "Below confidence", "none"],
    unavailable: ["无法推演", "Not projected", "none"],
    state_only: ["仅当前状态", "Current state only", "none"],
    at_threshold: ["已达关注阈值", "At threshold", "warning"],
    crossing: ["预计越线", "Crossing expected", "warning"],
    no_crossing: ["窗口内未越线", "No crossing", "info"]
  };

  function chartBadge(key) {
    var m = CHART_BADGE[key] || CHART_BADGE.unavailable;
    return C.badge(m[2], L(m[0], m[1]));
  }

  function num2(v) {
    return (v == null || !isFinite(Number(v))) ? "—" : Number(v).toFixed(2);
  }


  function finiteNum(v) {
    if (v === null || v === undefined || v === "") return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }

  function modelProb(r, risk) {
    if (r && r.risk_prob !== null && r.risk_prob !== undefined) return finiteNum(r.risk_prob);
    if (risk && risk.risk_prob !== null && risk.risk_prob !== undefined) return finiteNum(risk.risk_prob);
    return null;
  }

  function modelBand(r, risk) {
    return (r && r.risk_band_model) || (risk && risk.risk_band_model) || "";
  }

  function riskBandText(b) {
    var m = { low: L("低", "Low"), medium: L("中", "Medium"), high: L("高", "High") };
    return m[b] || (b ? b : L("未评估", "Not assessed"));
  }

  function mlLabel(k) {
    var m = { algal: L("藻斑", "Algal"), leaf_rot: L("叶腐", "Leaf rot"), phomopsis: L("拟茎点霉", "Phomopsis"), psyllid: L("木虱", "Psyllid"), psyllid_damage: L("木虱危害", "Psyllid damage"), leaf_hopper_damage: L("叶蝉危害", "Leafhopper damage") };
    return m[k] || k;
  }

  function topMultilabel(ml, n) {
    if (!ml || typeof ml !== "object") return [];
    return Object.keys(ml).map(function (k) { return [k, finiteNum(ml[k])]; })
      .filter(function (x) { return x[1] != null; })
      .sort(function (a, b) { return b[1] - a[1]; }).slice(0, n || 3);
  }

  function thresholdRuler(risk) {
    if (!risk || !risk.ok) return "";
    var s0 = finiteNum(risk.s0), th = finiteNum(risk.theta);
    if (s0 == null || th == null || th <= 0) return "";
    var end = finiteNum(risk.s_end);
    var max = Math.max(th * 1.25, s0 * 1.05, (end == null ? 0 : end * 1.05), 0.01);
    var s0p = Math.max(0, Math.min(100, s0 / max * 100));
    var thp = Math.max(0, Math.min(100, th / max * 100));
    var endp = end == null ? null : Math.max(0, Math.min(100, end / max * 100));
    var over = s0 >= th - 1e-9;
    var dist = th - s0;
    var cls = over ? "over" : (s0 >= th * 0.75 ? "near" : "safe");
    var safeW = Math.max(0, th * 0.75 / max * 100);
    var nearW = Math.max(0, th * 0.25 / max * 100);
    return '<div class="dx-threshold">' +
      '<div class="dx-threshold-hd"><span>' + esc(L("当前严重度 vs 关注阈值", "Current severity vs threshold")) + '</span><b class="' + cls + '">' +
      esc(over ? L("已达阈值", "At threshold") : L("距阈值 " + dist.toFixed(2), "Distance " + dist.toFixed(2))) + '</b></div>' +
      '<div class="dx-threshold-track">' +
      '<div class="dx-threshold-safe" style="width:' + safeW.toFixed(1) + '%"></div>' +
      '<div class="dx-threshold-near" style="left:' + safeW.toFixed(1) + '%;width:' + nearW.toFixed(1) + '%"></div>' +
      '<div class="dx-threshold-over" style="left:' + thp.toFixed(1) + '%;right:0"></div>' +
      '<div class="dx-threshold-line" style="left:' + thp.toFixed(1) + '%"></div>' +
      '<div class="dx-threshold-dot ' + cls + '" style="left:' + s0p.toFixed(1) + '%"></div>' +
      (endp == null ? "" : '<div class="dx-threshold-end" style="left:' + endp.toFixed(1) + '%"></div>') +
      '</div>' +
      '<div class="dx-threshold-labels"><span style="left:0">0</span><span class="dx-threshold-tick" style="left:' + thp.toFixed(1) + '%">' + esc(L("阈值 ", "Threshold ")) + th.toFixed(2) + '</span><span style="right:0">' + max.toFixed(2) + '</span></div>' +
      '<div class="dx-threshold-ft"><span>' + esc(L("当前 ", "Current ")) + s0.toFixed(2) + '</span>' +
      (endp == null ? "" : '<span>' + esc(L("窗口末 ", "End ")) + end.toFixed(2) + '</span>') +
      '</div></div>';
  }

  function riskSignal(r, risk, view, horizon) {
    if (view === "healthy" || view === "reject") return "";
    var usableProb = !!(risk && risk.ok && risk.level_basis !== "state_only"
      && !(Number(risk.capture_lag_days) > 30));
    var prob = usableProb ? modelProb(r, risk) : null;
    var band = usableProb ? modelBand(r, risk) : "";
    var sub = (r && r.risk_subclass) || (risk && risk.risk_subclass) || "";
    var ml = (r && r.multilabel) || (risk && risk.multilabel) || null;
    var tops = topMultilabel(ml, 3);
    var h = '<div class="dx-riskline">';
    // 单轴：判定只由 forecastRiskBlock 的 p_star 承担，这里不再生成"规则预计第 X 天"的第二结论
    if (sub) {
      h += '<div class="dx-subline"><span class="dx-chip">' + esc(L("风险子类 ", "Risk subclass ")) + esc(sub) +
        (r && r.risk_subclass_uncertain ? esc(L("（不确定）", " (uncertain)")) : "") + '</span></div>';
    }
    if (tops.length) {
      h += '<div class="dx-evidence"><span class="dx-evidence-h">' + esc(L("模型多标签证据（非预警概率）", "Model multi-label evidence (not warning probability)")) + '</span><div class="dx-evidence-chips">' +
        tops.map(function (x) { return '<span class="dx-chip">' + esc(mlLabel(x[0])) + ' ' + (x[1] * 100).toFixed(0) + '%</span>'; }).join("") +
        '</div></div>';
    }
    if (prob == null && !tops.length && !sub) {
      var empty = view === "state_only"
        ? L("本次仅有当前状态，未给出未来概率。", "Current state only; no future probability is shown.")
        : L("该作物暂未配置定量预警参数，仅展示识别结果。", "No quantitative warning parameters are configured for this crop; only the identification result is shown.");
      h += '<div class="dx-riskline-empty">' + esc(empty) + '</div>';
    }
    return h + '</div>';
  }

  function warningBriefHtml(r) {
    var b = r && r.warning_brief;
    if (!b || !b.headline) return "";
    var actions = b.actions || [];
    var review = b.review || {};
    var limits = b.limits || [];
    var reviewText = review.due
      ? L("建议 " + review.due + " 复查" + (review.days ? "（" + review.days + " 天后）" : ""),
          "Review on " + review.due + (review.days ? " (in " + review.days + " days)" : ""))
      : L("按系统规则复查", "Review per system rule");
    return '<div class="dx-brief">' +
      '<div class="dx-brief-hd"><span>' + esc(L("早期预警", "Early warning")) + '</span><b>' + esc(b.headline) + '</b></div>' +
      '<p class="dx-brief-why">' + esc(b.why || "") + '</p>' +
      '<div class="dx-brief-cols"><div><h5>' + esc(L("现在做什么", "What to do now")) + '</h5>' +
      (actions.length ? '<ul>' + actions.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join("") + '</ul>' : '<p>—</p>') +
      '</div><div><h5>' + esc(L("下次复查", "Next review")) + '</h5><p>' + esc(reviewText) + '</p></div></div>' +
      (limits.length ? '<div class="dx-brief-limits">' + limits.map(function (x) { return '<span>' + esc(x) + '</span>'; }).join("") + '</div>' : '') +
      '</div>';
  }

  // §8 未来风险区块：风险指数 / 曲线 / 防治适期 / 驱动因子 / 建议动作，顺序固定
  var FC_LEVEL_TEXT = { low: ["低", "Low"], medium: ["中", "Medium"],
    high: ["较高", "High"], severe: ["重度", "Severe"] };
  var TIMING_TEXT = { immediate: ["立即", "Now"], window: ["窗口内", "In window"],
    observe: ["观察", "Observe"] };

  function adviceItems(r, level) {
    var pb = (r && r.playbook) || {};
    var order = level === "low" ? ["watch", "care", "control"]
      : (level === "medium" ? ["control", "care", "watch"] : ["control", "care", "watch"]);
    for (var i = 0; i < order.length; i++) {
      var arr = pb[order[i]];
      if (arr && arr.length) return arr.slice(0, 3);
    }
    return [];
  }

  var ERR_CODE_TEXT = {
    NO_GEO: ["未提供地点，未取气象", "No location; weather skipped"],
    NO_THETA: ["该病种暂无可用阈值", "No usable threshold for this disease"],
    NO_WEATHER: ["未取得当地气象", "Local weather unavailable"],
    MODEL_DOWN: ["预测服务不可用", "Forecast service unavailable"],
    REJECT: ["图片无法识别", "Image not identifiable"],
    LOW_CONF: ["识别可信度不足", "Identification confidence too low"],
    BAD_IMAGE: ["图片无法读取", "Image unreadable"]
  };
  function errCodeText(code) {
    var m = ERR_CODE_TEXT[code];
    return m ? L(m[0], m[1]) : L("异常", "Error");
  }
  // 开关关闭（无 case）时也要显示：把 risk.reason 映射成同一套错误码
  var REASON_CODE = {
    no_geo: "NO_GEO", weather_unavailable: "NO_WEATHER", no_params: "NO_THETA"
  };

  function forecastRiskBlock(r) {
    var risk = (r && r.risk) || {};
    var fc = risk.forecast;
    // §7 / §3 规则 5：顶部 error_code（或等价 reason）必须显示
    var code = (r && r.error_code && r.error_code !== "OK")
      ? r.error_code : (REASON_CODE[risk.reason] || "");
    var errHtml = code
      ? '<div class="dx-fcwx-warn">' + esc(code + " · " + errCodeText(code)) + "</div>" : "";
    if (!fc) return errHtml ? '<div class="dx-fcwx">' + errHtml + "</div>" : "";
    var lv = fc.level || "low";
    var txt = FC_LEVEL_TEXT[lv] || FC_LEVEL_TEXT.low;
    var h = '<div class="dx-fcwx">' + errHtml;
    var siteMeta = risk.site || {};
    if (siteMeta.label) {
      h += '<div class="dx-fcwx-loc"><span class="dx-loc">' + esc(siteMeta.label) + "</span></div>";
    }
    if (fc.fallback || fc.fallback_rules) {
      // 区分两种降级：集群不可用但本地模型可用 vs 连本地模型都没有、只剩规则
      var warnText = fc.fallback_rules
        ? (fc.note || L("预测服务不可用，以下为规则建议", "Forecast service unavailable; rule advice below"))
        : L("集群预测服务不可用，已用本地模型出结果", "Cluster forecast unavailable; local model result shown");
      h += '<div class="dx-fcwx-warn">' + esc(warnText) + "</div>";
    }
    // §14.3 冷启动标注：无历史序列时走机理推演，页面必须标明来源不是学习模型
    if ((fc.forecast_source || fc.path) === "mechanistic_cold") {
      h += '<div class="dx-fcwx-warn">' + esc(L(
        "冷启动：该地块暂无历史序列，以下为基于当前状态与气象的机理推演，建议补充复查",
        "Cold start: no history for this plot; values are mechanistic inference from current state and weather - supplementary review advised")) + "</div>";
    }
    h += '<div class="dx-fcwx-hd"><span class="dx-label">' + esc(L("未来风险", "Future risk")) + "</span></div>";
    h += '<div class="dx-fcwx-grid">' +
      '<div class="dx-fcwx-idx"><span class="dx-label">' + esc(L("风险指数", "Risk index")) + "</span>" +
      '<div class="dx-fcwx-num lv-' + esc(lv) + '">' + (fc.risk_index == null ? "—" : esc(fc.risk_index)) + "</div>" +
      '<div class="dx-fcwx-bar"><i class="lv-' + esc(lv) + '" style="width:' + (fc.risk_index == null ? 0 : Math.max(0, Math.min(100, fc.risk_index))) + '%"></i></div>' +
      (fc.p_star == null ? "" : '<span class="dx-meta">' + esc(L(
        "30 天内越线概率 " + Math.round(Number(fc.p_star) * 100) + "%",
        "Crossing probability within 30 days: " + Math.round(Number(fc.p_star) * 100) + "%")) + "</span>") +
      '<div class="dx-fcwx-lv"><b class="lv-' + esc(lv) + '">' + esc(L(txt[0] + "风险", txt[1] + " risk")) + "</b>" +
      (fc.uncertain ? '<span class="dx-chip">' + esc(L("建议人工复核", "Manual review advised")) + "</span>" : "") +
      "</div></div>" +
      '<div class="dx-fcwx-win"><span class="dx-label">' + esc(L("防治适期", "Spray window")) + "</span>" +
      "<p>" + (fc.spray_window ? esc(fc.spray_window[0] + " ~ " + fc.spray_window[1])
        : esc(L("未来 30 天暂不需药", "No spraying needed in the next 30 days"))) + "</p>" +
      (fc.lead_days ? '<span class="dx-meta">' + esc(L("预警提前期 " + fc.lead_days + " 天", "Warning lead time: " + fc.lead_days + " days")) + "</span>" : "") +
      "</div></div>";
    h += fcCalendarHtml(fc);
    if (fc.curve && fc.curve.length) {
      h += '<div class="dx-fcwx-curve"><span class="dx-label">' + esc(L("未来越线概率", "Crossing probability")) +
        '<i class="dx-band-key">' + esc(L("经验带", "empirical band")) + "</i></span>" +
        '<div id="dxForecastCurve" style="height:150px"></div></div>';
    }
    if (fc.drivers && fc.drivers.length) {
      h += '<div class="dx-fcwx-drv"><span class="dx-label">' + esc(L("驱动因子", "Drivers")) + "</span><ul>" +
        fc.drivers.map(function (d) {
          return "<li><b>" + esc(d.name) + "</b><span>" + (isFinite(Number(d.value)) ? Number(d.value).toFixed(2) : "—") + "</span></li>";
        }).join("") + "</ul></div>";
    }
    // T4：建议按来源标注（specific=针对性 / generic=通用 / data_gap=数据缺口），
    // 不再有"建议为空就回退 playbook"的死分支——上游保证至少一条，且来源可审计
    var modelAdv = (fc.advice || []).slice(0, 5);
    if (modelAdv.length) {
      var tier = modelAdv[0].advice_source || "specific";
      var title = tier === "generic" ? L("通用建议", "General advice")
        : (tier === "data_gap" ? L("数据缺口提示", "Data gap") : L("针对性建议", "Targeted actions"));
      h += '<div class="dx-fcwx-adv" data-advice-source="' + esc(tier) + '"><span class="dx-label">' +
        esc(title) + "</span>";
      modelAdv.forEach(function (a) {
        var tm = a.timing_zh || (TIMING_TEXT[a.timing] ? L(TIMING_TEXT[a.timing][0], TIMING_TEXT[a.timing][1]) : "");
        h += '<div class="dx-adv-item"><b>' + esc(a.action || "") + "</b>" +
          (tm ? '<span class="dx-adv-time">' + esc(tm) + "</span>" : "") +
          (a.why ? '<div class="dx-adv-trig">' + esc(a.why) + "</div>" : "") + "</div>";
      });
      h += "</div>";
    }
    h += fcActionBar(fc);
    return h + "</div>";
  }

  function forecastCurveData() {
    var r = S.result || {};
    var fc = (r.risk && r.risk.forecast) || null;
    return (fc && fc.curve) || null;
  }

  // T7-1 风险日历条：四点到 30 天逐日线性插值，按概率四档着色
  function fcDailySeries(fc) {
    var pts = (fc && fc.curve) || [];
    if (!pts.length) return [];
    var out = [];
    for (var d = 0; d <= 30; d++) {
      var v = Number(pts[pts.length - 1].prob);
      if (d <= Number(pts[0].day)) {
        v = Number(pts[0].prob) * (d / Math.max(Number(pts[0].day), 1));
      } else {
        for (var i = 1; i < pts.length; i++) {
          var a = pts[i - 1], b = pts[i];
          if (d <= Number(b.day)) {
            var t = (d - Number(a.day)) / Math.max(Number(b.day) - Number(a.day), 1);
            v = Number(a.prob) + t * (Number(b.prob) - Number(a.prob));
            break;
          }
        }
      }
      out.push({ day: d, prob: Math.max(0, Math.min(1, v)) });
    }
    return out;
  }

  function fcBand(fc, daily) {
    if (fc && fc.curve_p10 && fc.curve_p90 && fc.curve_p10.length === daily.length) {
      return daily.map(function (x, i) {
        return [Number(fc.curve_p10[i]) || 0, Number(fc.curve_p90[i]) || 0];
      });
    }
    // warm：经验带宽 ±15%（不是统计置信区间，图注已写明）
    return daily.map(function (x) {
      return [Math.max(0, x.prob - 0.15), Math.min(1, x.prob + 0.15)];
    });
  }

  function fcCellClass(p) {
    if (p >= 0.7) return "sev";
    if (p >= 0.5) return "high";
    if (p >= 0.3) return "mid";
    return "low";
  }

  function fcCalendarHtml(fc) {
    var daily = fcDailySeries(fc);
    if (!daily.length) return "";
    var h = '<div class="dx-fcwx-cal"><span class="dx-label">' +
      esc(L("未来 30 天风险日历", "30-day risk calendar")) + "</span><div class=\"dx-cal-grid\">";
    daily.forEach(function (x) {
      h += '<i class="dx-cal-cell ' + fcCellClass(x.prob) + (x.day === 0 ? " today" : "") +
        '" title="' + esc(L("第 " + x.day + " 天 · " + Math.round(x.prob * 100) + "%",
          "Day " + x.day + " · " + Math.round(x.prob * 100) + "%")) + '"></i>';
    });
    return h + "</div></div>";
  }

  // T7-3 动作时间轴：立即 / 窗口 / 复查（都从 case 的 lead 与窗口派生）
  // 每行带一条 30 天轨道，按 lead 映射起止（§19.7：宽度按窗口起止映射到 30 天坐标）
  function fcActTrack(kind, lead) {
    var pct = function (d) { return Math.max(0, Math.min(100, Number(d) / 30 * 100)); };
    var a = 0, b = 0;
    if (kind === "now") { a = 0; b = 3; }
    else if (kind === "win" && lead) { a = Number(lead) - 2; b = Number(lead) + 1; }
    else if (kind === "rev" && lead) { a = Number(lead) + 1; b = Number(lead) + 4; }
    else return "";
    return '<div class="dx-act-track"><i style="left:' + pct(a) + '%;width:' +
      Math.max(2, pct(b) - pct(a)) + '%"></i></div>';
  }

  function fcActionBar(fc) {
    var lead = fc.lead_days;
    var win = fc.spray_window || null;
    var base = [];
    if (fc.timing === "immediate") {
      base.push({ k: "now", t: L("立即", "Now"), v: L("今天开始处置", "Start today") });
    }
    if (win) {
      base.push({ k: "win", t: L("窗口", "Window"), v: win[0] + " ~ " + win[1] });
      var end = new Date(win[1]);
      if (!isNaN(end.getTime())) {
        var rev = new Date(end.getTime() + 3 * 86400000);
        base.push({ k: "rev", t: L("复查", "Review"), v: rev.toISOString().slice(0, 10) });
      }
    } else {
      base.push({ k: "obs", t: L("观察", "Observe"), v: L("暂无窗口，按复查间隔复拍", "No window; re-check later") });
    }
    if (!base.length) return "";
    var h = '<div class="dx-fcwx-acts"><span class="dx-label">' +
      esc(L("动作时间轴", "Action timeline")) + "</span>";
    base.forEach(function (a) {
      h += '<div class="dx-act-row dx-act-' + a.k + '"><b>' + esc(a.t) + "</b><span>" + esc(a.v) +
        "</span>" + fcActTrack(a.k, lead) + "</div>";
    });
    return h + "</div>";
  }

  function mountForecastCurve(box) {
    var el = box && box.querySelector ? box.querySelector("#dxForecastCurve") : null;
    if (!el) return;
    var fc = ((S.result || {}).risk || {}).forecast || null;
    var daily = fcDailySeries(fc);
    if (!daily.length) return;
    var band = fcBand(fc, daily);
    var ink = (CG.chartTheme && CG.chartTheme().ink) || "#2b2b2b";
    // §T7 组件 2：阈值线与越线点必须画出来（阈值按 p>=0.5 的决策口径）
    var THRESH = 0.5;
    var cross = null;
    for (var i = 0; i < daily.length; i++) {
      if (daily[i].prob >= THRESH) { cross = daily[i]; break; }
    }
    var median = {
      type: "line", data: daily.map(function (d) { return d.prob; }), symbol: "none",
      lineStyle: { width: 2, color: ink }, itemStyle: { color: ink },
      markLine: { silent: true, symbol: "none", lineStyle: { type: "dashed", opacity: 0.6 },
        data: [{ yAxis: THRESH }] }
    };
    if (cross) {
      median.markPoint = { symbol: "circle", symbolSize: 8,
        data: [{ coord: [cross.day + "d", cross.prob] }] };
    }
    CG.chart(el, {
      grid: { left: 36, right: 12, top: 16, bottom: 24 },
      tooltip: { trigger: "axis", formatter: function (ps) {
        var p = (ps && ps[0]) || {};
        return (p.axisValue || "") + " · " + (Number(p.value) * 100).toFixed(1) + "%";
      } },
      xAxis: { type: "category", data: daily.map(function (d) { return d.day + "d"; }),
        axisLine: { lineStyle: { color: ink } }, axisTick: { show: false } },
      yAxis: { type: "value", min: 0, max: 1, splitLine: { lineStyle: { type: "dashed" } },
        axisLabel: { formatter: function (v) { return (v * 100).toFixed(0) + "%"; } } },
      series: [
        { type: "line", data: band.map(function (b) { return b[0]; }), lineStyle: { opacity: 0 },
          stack: "band", symbol: "none", areaStyle: { opacity: 0 } },
        { type: "line", data: band.map(function (b) { return Math.max(0, b[1] - b[0]); }),
          lineStyle: { opacity: 0 }, stack: "band", symbol: "none",
          areaStyle: { opacity: 0.16, color: ink } },
        median
      ]
    });
  }

  // ============================================================ T3/T4 预警工作台 v2
  // 数据只来自 GET /api/e2/cases/{id}/warning（warning_v2 契约），页面不读模型、不自己算概率。
  // 版式：一句结论 + 判定线数值 + 三张图（越线概率 / 严重度趋势 / 发病周期）+ 三桶动作。
  var WX_WORD = { healthy: ["健康", "Healthy"], crossed: ["已越线", "Crossed"],
    forecast: ["未来预测", "Forecast"], rejected: ["识别未通过", "Rejected"],
    insufficient: ["数据不足", "Insufficient"] };
  var WX_SRC_ZH = { used: "已使用", pending: "待获取", unavailable: "无数据", unused: "未使用" };
  var WX_MODEL_ZH = { mechanistic: "机理推演", learned: "模型预测" };

  function wxWord(state) {
    var m = WX_WORD[state] || WX_WORD.insufficient;
    return L(m[0], m[1]);
  }

  function wxNum(v, d) { return v == null ? "—" : Number(v).toFixed(d == null ? 2 : d); }
  function wxDay(d) { return L("第 " + d + " 天", "Day " + d); }
  function wxMd(s) { return s ? String(s).slice(5) : ""; }

  // 判定线数值行：让“离判定线多远”直接可见，而不是藏在图里
  function wxChips(f, wn, ch) {
    var th = f.threshold || {}, chips = [];
    if (th.s0 != null) chips.push([L("当前严重度", "Severity"), wxNum(th.s0)]);
    if (th.theta != null) chips.push([L("判定线", "Threshold"), wxNum(th.theta)]);
    // 不再给"比值 110%"这种模型内部比值：已越线时只说超出多少，人一眼能懂
    if (f.band === "crossed" && th.ratio_pct != null) {
      chips.push([L("超出判定线", "Over line"), Math.max(0, th.ratio_pct - 100) + "%"]);
    }
    if (ch.risk && wn.p30_pct != null) chips.push([L("30 天越线概率", "30-day crossing"), wn.p30_pct + "%"]);
    if (wn.cross_date) chips.push([L("预计越线", "Crosses"), wxMd(wn.cross_date)]);
    else if (wn.cross_window) chips.push([L("预计越线", "Crosses"), wn.cross_window]);
    if (wn.review_date) chips.push([L("复查", "Review"), wxMd(wn.review_date)]);
    // 3/7 天越线由“首个>=0.5 的期限”给出，但训练集里 3 天正例为 0、7 天仅 57 条：
    // 这类短期日期只能当提前准备，不能当确定结论。
    if (wn.evidence_level === "weak") chips.push([L("短期证据", "Short-term"), L("较弱", "weak")]);
    if (!chips.length) return "";
    return '<div class="wx-chips">' + chips.map(function (c) {
      return '<span class="wx-kv" data-k="' + esc(c[0]) + '"><i>' + esc(c[0]) + "</i>" + esc(c[1]) + "</span>";
    }).join("") + "</div>";
  }

  // 三桶动作：处理 / 养护 / 观察，各桶独立成列，不再拍平成一串模板
  function wxBucket(key, title, sub, list) {
    if (!list || !list.length) return "";
    return '<div class="wx-bucket" data-kind="' + esc(key) + '">' +
      '<div class="wx-bucket-hd"><b>' + esc(title) + "</b>" +
      (sub ? "<span>" + esc(sub) + "</span>" : "") + "</div>" +
      list.map(function (a) {
        return '<div class="wx-b-item"><span class="wx-b-when">' + esc(a.when || "") + "</span>" +
          '<div class="wx-b-txt"><b>' + esc(a.title || "") + "</b>" +
          (a.detail ? "<p>" + esc(a.detail) + "</p>" : "") + "</div></div>";
      }).join("") + "</div>";
  }

  async function renderWarning(r, rootEl) {
    var root = rootEl || document.getElementById("wxRoot");
    if (!root) return;
    var w;
    try {
      w = await C.get("/api/e2/cases/" + encodeURIComponent(r.case_id) + "/warning");
    } catch (e) {
      root.innerHTML = C.errorBox(L("预警数据加载失败，请刷新重试", "Failed to load warning view"));
      return;
    }
    var f = w.fact || {}, wn = w.warning || {}, ch = w.charts || {}, acts = w.actions || {};
    var st = w.state;
    var h = '<section class="dx-card dx-output wx-workbench wx-v2" data-state="' + esc(st) + '">';
    h += '<div class="wx-head"><div class="wx-fact">' +
      '<h3 id="wxDisease">' + esc(f.disease_zh || f.disease || "—") + "</h3>" +
      '<span class="wx-action">' + esc(wxWord(st)) + "</span></div>" +
      '<div class="wx-loc-wrap"><span class="wx-loc" id="wxLocation" title="' +
      esc(f.location_label || "") + '">' +
      esc(shortLoc(f.location_label) || "") + "</span>" +
      (w.brief_available ? '<button class="btn ghost" id="wxBriefBtn">' +
        esc(L("智能分析 / 追问", "Analysis & ask")) + "</button>" : "") + "</div></div>";
    h += '<p id="wxHeadline" class="wx-headline">' + esc(wn.headline || "") + "</p>";
    if (wn.subline) h += '<p id="wxSubline" class="wx-subline">' + esc(wn.subline) + "</p>";
    // 判定线数值必须可见；缺 θ 时不伪造，chip 自然不出现
    h += wxChips(f, wn, ch);
    // 三张图各管一个问题：会不会越线（概率）、越线后多严重（趋势）、什么时候显症（周期）
    var figs = "";
    if (ch.risk) figs += '<figure id="wxRisk" class="wx-figure wx-g-risk"></figure>';
    if (ch.severity) figs += '<figure id="wxSeverity" class="wx-figure wx-g-sev"></figure>';
    if (ch.cycle) figs += '<figure id="wxCycle" class="wx-figure wx-g-cyc"></figure>';
    if (figs) h += '<div class="wx-grid">' + figs + "</div>";
    h += '<div class="wx-buckets">' +
      wxBucket("control", L("现在处理", "Act now"), L("控制病害", "Control"), acts.control) +
      wxBucket("care", L("养护管理", "Caring"), L("降低环境适合度", "Lower suitability"), acts.care) +
      wxBucket("watch", L("继续观察", "Watch"), L("复查与记录", "Re-check"), acts.watch) +
      "</div>";
    if (st === "insufficient") {
      h += '<div class="wx-life"><button class="btn ghost" id="wxFix">' +
        esc(L("去补地点 / 重拍", "Add location / retake")) + "</button></div>";
    }
    if (["decided", "notified", "observed"].indexOf(w.stage) >= 0) {
      h += '<div class="wx-life"><button class="btn ghost" id="wxObserve">' +
        esc(L("已观察", "Observed")) + "</button>" +
        '<button class="btn ghost" id="wxClose">' + esc(L("结案", "Close")) + "</button></div>";
    }
    h += "</section>";
    root.innerHTML = h;
    // 旧的两维档位与新工作台可能矛盾（如"轻度"配"数据不足"）：这两种态下不展示旧档位
    if (st === "insufficient" || st === "rejected") {
      var oldState = document.querySelector(".dx-state-line");
      if (oldState) oldState.style.display = "none";
    }
    if (ch.risk) renderRisk(ch.risk);
    if (ch.severity) renderSeverity(ch.severity, st, wn);
    if (ch.cycle) renderCycle(ch.cycle);
    var bb = document.getElementById("wxBriefBtn");
    if (bb) bb.onclick = function () { openBrief(w); };
    var fx = document.getElementById("wxFix");
    if (fx) fx.onclick = function () {
      var card = document.getElementById("dgDrop");
      if (card) card.scrollIntoView({ behavior: "smooth", block: "center" });
    };
    var ob = document.getElementById("wxObserve");
    if (ob) ob.onclick = function () {
      ob.disabled = true;
      C.post("/api/e2/cases/" + encodeURIComponent(w.case_id) + "/observe",
        { note: L("页面标记已观察", "Observed from workbench") })
        .then(function () { renderWarning(r); })
        .catch(function (e) { ob.disabled = false; C.toast && C.toast(e.message); });
    };
    var cl = document.getElementById("wxClose");
    if (cl) cl.onclick = function () {
      cl.disabled = true;
      C.post("/api/e2/cases/" + encodeURIComponent(w.case_id) + "/close",
        { outcome: "closed", note: L("页面结案", "Closed from workbench") })
        .then(function () { renderWarning(r); })
        .catch(function (e) { cl.disabled = false; C.toast && C.toast(e.message); });
    };
  }

  // 只有经纬度时压成短标签，完整值进 title；有地名就原样显示
  function shortLoc(s) {
    s = String(s || "");
    var m = s.match(/^(-?\d+\.\d+),\s*(-?\d+\.\d+)$/);
    return m ? Number(m[1]).toFixed(1) + "°, " + Number(m[2]).toFixed(1) + "°" : s;
  }

  function wxPct(v) {
    return v == null ? "—" : Math.round(Number(v) * 100) + "%";
  }

  // 图 1：未来 30 天越线概率（累计、单调）。只有 forecast 态才有，避免“已越线 + 概率”同屏。
  function renderRisk(t) {
    var box = document.getElementById("wxRisk");
    if (!box) return;
    var pts = (t.points || []).slice();
    if (!pts.length) { box.innerHTML = ""; return; }
    var rows = pts.reverse();
    box.innerHTML = '<div class="wx-fig-hd">' +
      esc(L("未来 30 天越线概率（累计）", "30-day crossing probability")) + "</div>" +
      '<div id="wxRiskChart" style="height:150px"></div>';
    CG.chart(document.getElementById("wxRiskChart"), {
      grid: { left: 56, right: 42, top: 6, bottom: 18 },
      tooltip: { trigger: "axis", axisPointer: { type: "shadow" }, formatter: function (ps) {
        var q = (ps && ps[0]) || {};
        return q.name + " · " + (q.value == null ? "—" : q.value + "%");
      } },
      xAxis: { type: "value", max: 100, interval: 50, axisLabel: { formatter: "{value}%", fontSize: 9 },
        splitLine: { lineStyle: { type: "dashed", color: "#eee9e1" } } },
      yAxis: { type: "category", data: rows.map(function (p) { return wxDay(p.day); }),
        axisTick: { show: false }, axisLine: { lineStyle: { color: "#dcd7cf" } },
        axisLabel: { fontSize: 11 } },
      series: [{ type: "bar", barWidth: 13,
        data: rows.map(function (p) {
          var v = p.pct == null ? 0 : Number(p.pct);
          return { value: v, itemStyle: { color: v >= 50 ? "#b5443a" : "#456451",
            borderRadius: [0, 4, 4, 0] } };
        }),
        label: { show: true, position: "right", formatter: "{c}%", fontSize: 11 },
        markLine: { silent: true, symbol: "none",
          lineStyle: { type: "dashed", color: "#b5443a", opacity: 0.7 },
          label: { formatter: "50%", position: "insideEndTop", fontSize: 9 },
          data: [{ xAxis: 50 }] } }]
    });
  }

  // 图 2：严重度 30 天趋势（机理推演，不是概率）。点出判定线与越线日。
  function renderSeverity(s, st, wn) {
    var box = document.getElementById("wxSeverity");
    if (!box) return;
    if (!s || !s.points || s.points.length < 2) { box.innerHTML = ""; return; }
    var th = (s.threshold == null ? null : Number(s.threshold));
    var cd = (wn && wn.cross_day != null) ? Number(wn.cross_day)
      : (s.crossed && s.cross_day != null ? Number(s.cross_day) : null);
    var meta = '<div class="wx-sev-meta">' +
      '<span>' + esc(L("当前", "Now")) + ' <b class="' + (th != null && s.current >= th ? "hot" : "cool") + '">' +
      wxNum(s.current) + "</b></span>" +
      '<span>' + esc(L("第 30 天", "Day 30")) + ' <b class="' + (th != null && s.end >= th ? "hot" : "cool") + '">' +
      wxNum(s.end) + "</b></span>" +
      (s.peak == null ? "" : '<span>' + esc(L("峰值", "Peak")) + " <b>" + wxNum(s.peak) + "</b></span>") +
      (th == null ? "" : '<span>' + esc(L("判定线", "Threshold")) + " <b>" + wxNum(th) + "</b></span>") +
      "</div>";
    box.innerHTML = '<div class="wx-fig-hd">' +
      esc(L("严重度发展趋势 · 未来 30 天", "Severity trend · next 30 days")) + "</div>" +
      meta + '<div id="wxSeverityChart" style="height:160px"></div>';
    var days = s.points.map(function (_, i) { return i + "d"; });
    var series = {
      type: "line", data: s.points, symbol: "none", smooth: false,
      lineStyle: { width: 2, color: "#456451" }, itemStyle: { color: "#456451" },
      areaStyle: { opacity: 0.10, color: "#456451" }
    };
    if (th != null) {
      series.markLine = { silent: true, symbol: "none",
        lineStyle: { type: "dashed", color: "#b5443a", opacity: 0.8 },
        label: { formatter: L("判定线", "Threshold"), position: "insideEndTop" },
        data: [{ yAxis: th }] };
    }
    if (cd != null && s.points[cd] != null) {
      series.markPoint = { symbol: "circle", symbolSize: 9,
        itemStyle: { color: "#b5443a" },
        label: { formatter: st === "crossed" ? L("已越线", "Crossed")
          : L("预计越线", "Crosses"), position: "top", fontSize: 10 },
        data: [{ coord: [cd + "d", Number(s.points[cd])] }] };
    }
    CG.chart(document.getElementById("wxSeverityChart"), {
      grid: { left: 34, right: 16, top: 14, bottom: 24 },
      tooltip: { trigger: "axis", formatter: function (ps) {
        var q = (ps && ps[0]) || {};
        var d = String(q.axisValue || "").replace("d", "");
        return L("第 " + d + " 天 · ", "Day " + d + " · ") + Number(q.value || 0).toFixed(2);
      } },
      xAxis: { type: "category", data: days, boundaryGap: false,
        axisTick: { show: false }, axisLine: { lineStyle: { color: "#dcd7cf" } },
        axisLabel: { interval: 5, fontSize: 9 } },
      yAxis: { type: "value", min: 0, max: 1,
        splitLine: { lineStyle: { type: "dashed", color: "#eee9e1" } },
        axisLabel: { formatter: function (v) { return Number(v).toFixed(2); } } },
      series: [series]
    });
  }

  // 图 3：发病周期条（潜育期 → 显症扩散期），标今天与预计/已越线日。
  // 这张图回答“什么时候显症、防治窗口在哪”，与概率无关。
  function renderCycle(c) {
    var box = document.getElementById("wxCycle");
    if (!box) return;
    var stages = (c && c.stages) || [];
    if (!stages.length) { box.innerHTML = ""; return; }
    var H = Number(c.horizon || 30);
    var h = '<div class="wx-fig-hd">' +
      esc(L("发病周期 · 从侵染到显症扩散", "Disease cycle · infection to spread")) + "</div>";
    h += '<div class="wx-cyc">';
    stages.forEach(function (s) {
      var w = Math.max(6, (Number(s.end_day) - Number(s.start_day)) / H * 100);
      h += '<div class="wx-cyc-seg ' + esc(s.key || "") + '" style="width:' + w + '%" title="' +
        esc(s.note || "") + '"><b>' + esc(s.label || "") + "</b><span>" +
        esc(L("第 " + s.start_day + "–" + s.end_day + " 天", "Day " + s.start_day + "–" + s.end_day)) +
        "</span></div>";
    });
    h += "</div>";
    h += '<div class="wx-cyc-notes">' + stages.map(function (s) {
      return s.note ? "<p>" + esc(s.note) + "</p>" : "";
    }).join("") + "</div>";
    var marks = (c.markers || []).map(function (m) {
      return '<span class="wx-chip">' + esc(m.label) + (m.day ? " · " + wxDay(m.day) : "") + "</span>";
    }).join("");
    if (marks) h += '<div class="wx-cyc-mark">' + marks + "</div>";
    box.innerHTML = h;
  }

  // 追问块：空状态只有一行输入，问过的 Q/A 依次追加，不刷新页面
  function wxAskBlock() {
    return '<div class="wx-ask" id="wxAsk">' +
      '<div class="wx-ask-hd">' + esc(L("继续问这条预警", "Ask about this warning")) + "</div>" +
      '<div class="wx-ask-log" id="wxAskLog"></div>' +
      '<div class="wx-ask-row"><input id="wxAskInput" class="wx-ask-input" type="text" maxlength="300" placeholder="' +
      esc(L("多久会发病？会不会扩散？现在该怎么处理？", "When will symptoms show? Will it spread?")) +
      '"><button class="btn" id="wxAskBtn">' + esc(L("提问", "Ask")) + "</button></div></div>";
  }

  function bindAsk(w) {
    var btn = document.getElementById("wxAskBtn");
    var inp = document.getElementById("wxAskInput");
    if (!btn || !inp || btn.getAttribute("data-bound")) return;
    btn.setAttribute("data-bound", "1");
    function send() {
      var q = (inp.value || "").trim();
      if (!q) return;
      inp.value = "";
      var log = document.getElementById("wxAskLog");
      if (!log) return;
      log.insertAdjacentHTML("beforeend", '<div class="wx-ask-q">' + esc(q) + "</div>");
      log.insertAdjacentHTML("beforeend", '<div class="wx-ask-a loading">' +
        esc(L("思考中…", "Thinking…")) + "</div>");
      var last = log.lastElementChild;
      C.post("/api/e2/cases/" + encodeURIComponent(w.case_id) + "/ask", { question: q })
        .then(function (res) {
          var cites = (res && res.citations) || [];
          var extra = cites.length ? '<div class="wx-ask-cites">' + cites.slice(0, 3).map(function (c) {
            return c.url ? '<a href="' + esc(c.url) + '" target="_blank" rel="noopener">' +
              esc(c.title || c.url) + "</a>" : esc(c.title || "");
          }).join("") + "</div>" : "";
          var tag = (res && res.fallback) ? '<span class="wx-ask-tag">' +
            esc(L("规则回答（未配置大模型）", "Rule-based (no LLM configured)")) + "</span>" : "";
          if (last) {
            last.className = "wx-ask-a";
            last.innerHTML = tag + esc((res && res.answer) || L("资料里没有能回答这个问题的内容。",
              "No answer found.")) + extra;
          }
        })
        .catch(function (e) {
          if (last) {
            last.className = "wx-ask-a err";
            last.textContent = (e && e.message) || L("提问失败，稍后重试", "Ask failed");
          }
        });
    }
    btn.onclick = send;
    inp.onkeydown = function (e) { if (e.key === "Enter") { e.preventDefault(); send(); } };
  }

  function briefBody(b, w) {
    var h = '<h3>' + esc(L("智能分析", "Smart analysis")) + "</h3>";
    h += '<div class="wx-brief-sys">' + esc(w.warning.headline || "") + "</div>";
    h += '<p class="wx-brief-summary">' + esc(b.summary || b.now || "") + "</p>";
    var finds = b.findings || [];
    if (finds.length) {
      h += '<div class="wx-brief-hd">' + esc(L("外部情报", "External findings")) + "</div>";
      h += '<div class="wx-brief-find">' + finds.map(function (f) {
        var u = f.source_url || f.url;
        return "<div><b>" + esc(f.claim || "") + "</b> " +
          (u ? '<a href="' + esc(u) + '" target="_blank" rel="noopener">' +
            esc(f.source_title || u) + "</a>" : "") +
          (f.date ? ' <span class="wx-chip">' + esc(f.date) + "</span>" : "") + "</div>";
      }).join("") + "</div>";
    } else if (b.citations && b.citations.length) {
      h += '<div class="wx-brief-find">' + b.citations.map(function (c) {
        return "<div><a href=\"" + esc(c.url || "#") + '" target="_blank" rel="noopener">' +
          esc(c.title || c.url || "") + "</a></div>";
      }).join("") + "</div>";
    }
    var acts = b.actions || b.todo || [];
    if (acts.length) {
      h += '<div class="wx-brief-hd">' + esc(L("补充建议", "Additional actions")) + "</div>";
      h += '<div class="wx-brief-acts">' + acts.slice(0, 3).map(function (a) {
        var ext = /^https?:\/\//i.test(String(a.source || ""));
        return '<div><span class="wx-when">' + esc(a.when || "") + "</span>" +
          esc(a.action || "") + ' <span class="wx-chip">' +
          esc(ext ? L("外部建议", "External") : L("系统建议", "System")) + "</span></div>";
      }).join("") + "</div>";
    }
    var rel = b.relationship || null;
    if (rel && (rel.note || rel.type)) {
      var relZh = { consistent: L("一致", "Consistent"),
                    supplement: L("补充", "Supplement"),
                    conflict: L("冲突", "Conflict") }[rel.type] || L("一致", "Consistent");
      h += '<div class="wx-brief-rel" data-type="' + esc(rel.type || "consistent") + '">' +
        esc(L("与系统结论的关系：", "Relation to the system conclusion: ") + relZh +
          (rel.note ? "，" + rel.note : "")) + "</div>";
    }
    var cites = b.citations || [];
    if (cites.length) {
      h += '<div class="wx-brief-hd">' + esc(L("来源", "Sources")) + '</div><div class="wx-brief-cites">' +
        cites.map(function (c) {
          var u = c.url;
          return "<div>" + (u ? '<a href="' + esc(u) + '" target="_blank" rel="noopener">' +
            esc(c.title || u) + "</a>" : esc(c.title || "")) + "</div>";
        }).join("") + "</div>";
    }
    return h;
  }

  function openBrief(w) {
    // 外部情报 + 追问共用一个抽屉：先给加载态，brief 回来后再画，追问块始终在底部
    var html = '<h3>' + esc(L("智能分析 / 追问", "Analysis & ask")) + "</h3>" +
      '<div class="wx-brief-sys">' + esc(w.warning.headline || "") + "</div>" +
      '<div class="wx-brief-loading">' + esc(L("检索外部信息 → 对照本地知识 → 生成建议",
        "Searching → cross-checking → writing")) + "</div>" +
      wxAskBlock();
    C.openDrawer(html);
    bindAsk(w);
    C.post("/api/e2/cases/" + encodeURIComponent(w.case_id) + "/brief", {}).then(function (b) {
      C.openDrawer(briefBody(b, w) + wxAskBlock());
      bindAsk(w);
    }).catch(function () {
      C.openDrawer('<h3>' + esc(L("智能分析 / 追问", "Analysis & ask")) + "</h3>" +
        '<p>' + esc(L("本次没有找到新的外部信息，系统结论不变", "No new external information")) +
        "</p>" + wxAskBlock());
      bindAsk(w);
    });
  }

  // 旧面板：只在没有 case（流水线关闭）时回退使用，不作为验收路径
  function forecastPanel(r, risk) {
    var view = chartState(r, risk);
    var horizon = horizonDays(risk);
    var base = (risk && risk.projection_start) || (r.created_at ? String(r.created_at).slice(0, 10) : "");
    var curve = (risk && risk.s_curve) || [];
    var drawable = curve.length >= 2 &&
      (view === "at_threshold" || view === "crossing" || view === "no_crossing");
    var title = horizon
      ? L("未来 " + horizon + " 天越线预警", horizon + "-day crossing warning")
      : L("未来越线预警", "Crossing warning");
    var h = '<div class="dx-forecast"><div class="dx-forecast-hd"><div>' +
      '<span class="dx-label">' + esc(L("未来发展预警", "Future warning")) + "</span>" +
      "<h4>" + esc(title) + "</h4></div></div>" + forecastRiskBlock(r);

    // 唯一判定在上面的 forecastRiskBlock；下面的严重度曲线只作为参考情景，默认折叠
    var refHead = '<summary>' + esc(L("情景推演（参考，不参与判定）",
      "Scenario projection (reference, not used for the verdict)")) + "</summary>";
    if (drawable) {
      h += '<details class="dx-scenario">' + refHead +
        '<div class="dx-chart-wrap">' + trendChart(risk, r) + chartEventCard(risk, horizon) + "</div>" +
        chartKey(risk, horizon) + chartBasis(risk, horizon) + "</details>";
    } else {
      h += '<details class="dx-scenario">' + refHead +
        '<div class="dx-verdict">' + verdictHtml(view, risk, horizon, base, r) + "</div></details>";
    }
    return h + "</div>" + planBlocks(r.playbook);
  }

  // 数值条：当前值 / 窗口末预测 / 关注阈值 + 两种线型说明
  function chartKey(risk, horizon) {
    var th = finiteNum(risk && risk.theta);
    var s0 = finiteNum(risk && risk.s0);
    var sEnd = finiteNum(risk && risk.s_end);
    var w = (risk && risk.weather) || {};
    var hasExt = w.extended_days != null && Number(w.extended_days) > 0;
    var h = '<div class="dx-chart-meta">';
    if (s0 != null) h += "<span><i>" + esc(L("当前", "Now")) + "</i>" + num2(s0) + "</span>";
    if (sEnd != null) h += "<span><i>" + esc(L("第 " + horizon + " 天", "Day " + horizon)) + "</i>" + num2(sEnd) + "</span>";
    if (th != null) h += "<span><i>" + esc(L("关注阈值", "Threshold")) + "</i>" + num2(th) + "</span>";
    h += '<span class="dx-lg"><i></i>' + esc(L("模型预测", "Model")) + "</span>";
    if (hasExt) h += '<span class="dx-lg"><i class="dash"></i>' + esc(L("延伸预测", "Extrapolated")) + "</span>";
    return h + "</div>";
  }

  // 未越线时把"距阈值多少"标在参考图内，不下"未达到阈值"的系统结论
  function chartEventCard(risk, horizon) {
    if (!risk || risk.crossed == null || risk.crossed) return "";
    var th = finiteNum(risk.theta);
    var sEnd = finiteNum(risk.s_end);
    var gap = (th != null && sEnd != null) ? (th - sEnd) : null;
    if (gap == null) return "";
    return '<div class="dx-event-card"><b>' + esc(L("阈值距离", "Gap to threshold")) + "</b>" +
      "<span>" + esc(gap > 0 ? num2(gap) : L("已越过", "crossed")) + "</span></div>";
  }

  // 情景推演的措辞：只用"情景/参考"，不下越线判定（判定只由 p_star 主卡承担）
  function scenarioCrossText(day, dateStr, theta) {
    return L("情景推演：第 " + day + " 天" + (dateStr ? "（" + dateStr + "）" : "") +
      "越过严重度阈值 " + theta + "（参考）",
      "Scenario: severity crosses " + theta + " on day " + day +
      (dateStr ? " (" + dateStr + ")" : "") + " (reference)");
  }

  // 辅助指标移到预测依据里，默认折叠，不抢图的注意力
  function chartBasis(risk, horizon) {
    var meta = chartMeta(risk, horizon, false);
    if (!meta) return "";
    return '<details class="dx-basis-mini"><summary>' +
      esc(L("预测依据", "Basis")) + "</summary>" + meta + "</details>";
  }

  // 气象数值：与截图版一致，取已存窗口汇总，不新算
  // 养护 / 早期干预 / 持续观察：条目直接来自后端 playbook，按段落紧凑排列
  function planBlocks(pb) {
    if (!pb) return "";
    var rows = [
      [L("养护方案", "Field care"), pb.care],
      [L("早期干预", "Early intervention"), pb.control],
      [L("持续观察", "Keep watching"), pb.watch]
    ];
    var html = "";
    rows.forEach(function (g) {
      var items = g[1] || [];
      if (!items.length) return;
      html += '<div class="dx-plan-row"><span>' + esc(g[0]) + "</span><p>" +
        items.map(function (x) { return esc(x); }).join(" · ") + "</p></div>";
    });
    return html ? '<div class="dx-plan">' + html + "</div>" : "";
  }

  function verdictHtml(view, risk, horizon, base, r) {
    var s0 = num2(risk && risk.s0);
    var th = num2(risk && risk.theta);
    if (view === "healthy") {
      return esc(L("健康叶片不生成未来病害推演。", "No future projection is produced for a healthy leaf."));
    }
    if (view === "reject") {
      return esc(L("本次识别未达可信阈值，不展示未来趋势。",
        "Identification is below the confidence threshold; no future trend is shown."));
    }
    if (view === "unavailable") {
      var why = risk && risk.reason
        ? reasonText(risk.reason) : L("依据不足", "Insufficient evidence");
      var mp = modelProb(r, risk);
      if (mp != null) {
        return esc(L("规则曲线不可用（" + why + "）；模型给出 30 天越线概率 " + (mp * 100).toFixed(1) + "%。",
          "The rule curve is unavailable (" + why + "); the model gives a 30-day crossing probability of " + (mp * 100).toFixed(1) + "%."));
      }
      return esc(L("本次无法形成未来趋势：" + why + "。",
        "No future trend can be produced: " + why + "."));
    }
    if (view === "state_only") {
      var why2 = risk && risk.reason
        ? reasonText(risk.reason) : L("依据不足", "Insufficient evidence");
      return esc(L("本次未纳入未来天气，只保留当前状态：" + why2 + "。",
        "Future weather was not included; only the current state is kept: " + why2 + "."));
    }
    if (view === "at_threshold") {
      if (risk && (risk.s_curve || []).length >= 2) {
        return '<b>' + esc(L("情景起点：当前严重度 " + s0 + " 已达严重度阈值 " + th + "（参考）。",
          "Scenario start: severity " + s0 + " is at the severity threshold " + th + " (reference).")) + "</b> " +
          esc(L("下方曲线用于观察后续是否继续上升。", "The curve below shows whether it keeps rising."));
      }
      return '<b>' + esc(L("情景起点：当前严重度 " + s0 + " 已达严重度阈值 " + th + "（参考）。",
        "Scenario start: severity " + s0 + " is at the severity threshold " + th + " (reference).")) + "</b> " +
        esc(L("本次无可用气象序列，未做未来趋势推演。",
          "No usable weather series, so no future trend is projected."));
    }
    if (view === "crossing") {
      var d = addDays(base, risk.day) || "";
      return '<b>' + esc(scenarioCrossText(risk.day, d, th)) + "</b>";
    }
    return esc(L("情景推演：窗口内未越过严重度阈值 " + th + "（当前 " + s0 +
      "，窗口末 " + num2(risk && risk.s_end) + "；参考）",
      "Scenario: severity stays below " + th + " within the window (current " + s0 +
      ", end " + num2(risk && risk.s_end) + "; reference)."));
  }

  function chartLegend(risk) {
    var w = (risk && risk.weather) || {};
    if (w.forecast_days == null || w.extended_days == null || Number(w.extended_days) <= 0) return "";
    return '<div class="dx-legend">' +
      '<span class="dx-lg"><i></i>' + esc(L("预报驱动", "Forecast-driven")) + "</span>" +
      '<span class="dx-lg"><i class="dash"></i>' + esc(L("延伸驱动", "Extrapolated")) + "</span>" +
      "</div>";
  }

  // 数值行：单行紧凑，把窗口与气象汇总并进来，避免多占一行
  function chartMeta(risk, horizon, noCurve) {
    var w = (risk && risk.weather) || {};
    var items = [];
    if (risk && risk.s0 != null) items.push([L("当前", "Now"), num2(risk.s0)]);
    if (risk && risk.theta != null) items.push([L("阈值", "Threshold"), num2(risk.theta)]);
    if (!noCurve && risk && risk.s_end != null) {
      items.push([L("末日", "End"), num2(risk.s_end)]);
    }
    if (w.t_mean != null) items.push([L("均温", "Mean"), w.t_mean + "℃"]);
    if (w.rain_sum != null) items.push([L("降雨", "Rain"), w.rain_sum + "mm"]);
    if (w.wet_days != null) items.push([L("湿润日", "Wet"), String(w.wet_days)]);
    if (w.forecast_days != null && w.extended_days != null) {
      items.push([L("分段", "Phases"),
        L("0–" + w.forecast_days + " 天模型预测，其后按末段均值延伸",
          "0–" + w.forecast_days + " model, then extrapolated")]);
    }
    if (!items.length) return "";
    var src = (risk && risk.fetched_at)
      ? '<span class="dx-src">Open-Meteo · ' + esc(timeStr(risk.fetched_at).slice(0, 5)) + "</span>" : "";
    return '<div class="dx-chart-meta">' + items.map(function (x) {
      return "<span><i>" + esc(x[0]) + "</i>" + esc(x[1]) + "</span>";
    }).join("") + src + "</div>";
  }

  function oldWindowNote(horizon) {
    if (!horizon || Number(horizon) >= 30) return "";
    return L("该记录为 " + horizon + " 天旧口径，按当时窗口展示。",
      "This record uses the older " + horizon + "-day window and is shown as recorded.");
  }

  function caveatText(view) {
    var s = L("曲线为条件推演，不是概率预测，也不是真实观测；关注阈值按训练严重度分布设定，不是田间防治指标。",
      "The curve is a conditional projection, not a probability forecast or an observation; the attention threshold is a training-distribution quantile, not a field-validated control threshold.");
    if (view === "no_crossing") {
      s = L("未越线不等于无病害或无需管理。", "No crossing does not mean no disease or no need for management.") + s;
    }
    return s;
  }

  function basisDetails(r, risk) {
    var w = (risk && risk.weather) || {};
    var site = (risk && risk.site) || {};
    var chips = "";
    if (w.ok) {
      if (w.t_mean != null) chips += '<span class="dx-chip">' + esc(L("平均 ", "Mean ")) + esc(w.t_mean) + "℃</span>";
      if (w.rain_sum != null) chips += '<span class="dx-chip">' + esc(L("累计降雨 ", "Rain ")) + esc(w.rain_sum) + "mm</span>";
      if (w.wet_days != null) chips += '<span class="dx-chip">' + esc(L("湿润日 ", "Wet days ")) + esc(w.wet_days) + "</span>";
    }
    var btn = (r.weather_days || []).length
      ? '<button class="dx-link" id="dgWxBtn">' + esc(L("逐日气象", "Daily weather")) + "</button>" : "";
    var line = [];
    if (site.name) line.push(L("地点 " + site.name, "Site " + site.name));
    if (risk && risk.fetched_at) line.push(L("气象获取于 " + timeStr(risk.fetched_at), "fetched " + timeStr(risk.fetched_at)));
    if (!chips && !btn && !line.length) return "";
    return '<details class="dx-basis-mini"><summary>' + esc(L("预测依据", "Basis")) + "</summary>" +
      ((chips || btn) ? '<div class="dx-wx">' + chips + btn + "</div>" : "") +
      (line.length ? '<div class="dx-unit">' + esc(line.join(" · ")) + "</div>" : "") +
      "</details>";
  }

  function confText(band, triage) {
    if (triage === "reject") return L("未达可信阈值，仅作候选参考", "Below threshold; candidate only");
    if (band === "medium") return L("建议结合田间症状复核后再处置", "Verify field symptoms before acting");
    return L("图像特征清晰，结果可直接使用", "Clear image; result usable");
  }
  function stateExplain(r, ev) {
    if (r.state_band === "healthy") return L("未检出病斑，保持观察。", "No lesions detected; keep monitoring.");
    if (r.state_band === "unknown") return L("缺少可靠的严重度依据。", "No reliable severity evidence.");
    return ev + "；" + L("按病种干预阈值分档。", "banded against the disease threshold.");
  }

  function riskSub(risk, site) {
    if (!site) return esc(L("未提供地点", "No location"));
    if (!risk || !risk.ok) return esc(L("无法评估", "Not assessed"));
    if (risk.level_basis === "state_only") return esc(L("仅基于当前状态", "State only"));
    return esc(L("含未来天气", "With future weather"));
  }

  function riskBlock(r, risk, site) {
    if (!risk || !risk.ok) {
      return kv(L("未来风险", "Future risk"), riskBadge("unassessable")) +
        kv(L("无法评估原因", "Why not assessed"), esc(reasonText((risk || {}).reason))) +
        '<div class="ro-note mt12">' +
        esc(L("无法评估不等于低风险；补齐依据后可重新评估。", "Not assessed does not mean low risk.")) + "</div>";
    }
    var w = risk.weather || {};
    var trend = trendText(risk.s_curve);
    var h = (risk.quality_warning
      ? '<div class="ro-note">' +
        esc(L("图片短边小于 224 像素，识别与评估结果的可靠性下降，建议用更高分辨率原图复核。",
          "Image short side is below 224 px; reliability is reduced. Re-check with a higher-resolution image.")) +
        "</div>" : "") +
      (!site
        ? '<div class="ro-note">' +
          esc(L("未提供地点：未纳入未来天气，以下为仅基于当前状态的评估。",
            "No location: future weather was not included; the assessment below is state-only.")) +
          "</div>" : "") +
      kv(L("未来风险", "Future risk"), riskBadge(r.risk_band) + " " +
      (risk.level_basis === "state_only"
        ? '<span class="ev-sub">' + esc(L("仅基于当前状态，未纳入未来天气", "State only; future weather not included")) + "</span>"
        : "")) +
      kv(L("评估周期", "Window"), esc(w.window_days
        ? L("未来 " + w.window_days + " 天（预报 " + w.forecast_days + " 天 + 延伸 " + w.extended_days + " 天）",
            "Next " + w.window_days + " days (" + w.forecast_days + " forecast + " + w.extended_days + " extended)")
        : "—")) +
      kv(L("当前状态", "Current state"), stateBadge(r.state_band)) +
      kv(L("发展趋势", "Trend"), esc(trend)) +
      kv(L("阈值判断", "Threshold"), esc(thresholdText(risk, r.created_at))) +
      kv(L("主要依据", "Basis"), esc(basisText(risk, w))) +
      kv(L("参数证据", "Parameter evidence"),
        esc(risk.evidence === "weak" ? L("较弱（结论已按规则封顶）", "Weak (capped by rule)")
          : L("较强", "Strong"))) +
      (risk.note ? kv(L("评估提示", "Note"), esc(risk.note)) : "");
    var chart = trendChart(risk);
    if (chart) {
      h += '<div class="mt12">' + chart + "</div>" +
        '<div class="ev-sub">' +
        esc(L("曲线基于当前严重程度、病种发展与当地天气条件推演，不是发生可能性的估计。",
          "The curve is a conditional projection from current severity, disease parameters and local weather; it is not an occurrence estimate.")) +
        "</div>";
    }
    return h;
  }

  function thresholdText(risk, base) {
    if (!risk || risk.crossed == null) {
      return L("本次未做阈值推演（无气象序列）", "No threshold projection (no weather series)");
    }
    var th = Number(risk.theta);
    var s0 = risk.s0 != null ? Number(risk.s0) : null;
    if (isFinite(th) && th > 0 && s0 != null && s0 >= th - 1e-9) {
      return L("当前严重度已达到关注阈值", "Current severity has reached the attention threshold");
    }
    var h = horizonDays(risk);
    if (!risk.crossed) {
      return h ? L("未来 " + h + " 天内未预测到阈值越线", "Threshold not reached within the next " + h + " days")
        : L("评估周期内未达到关注阈值", "Threshold not reached within the window");
    }
    var d = addDays(base, risk.day);
    return L("预计第 " + risk.day + " 天达到关注阈值" + (d ? "（约 " + d + "）" : ""),
      "Expected to reach the threshold on day " + risk.day + (d ? " (about " + d + ")" : ""));
  }

  function trendText(curve) {
    if (!curve || curve.length < 2) return L("未推演", "Not projected");
    var a = Number(curve[0]), b = Number(curve[curve.length - 1]);
    if (b - a > 0.05) return L("上升", "Rising");
    if (a - b > 0.05) return L("下降", "Falling");
    return L("基本平稳", "Broadly stable");
  }
  function basisText(risk, w) {
    if (risk.level_basis === "state_only") return L("当前病害状态", "Current state");
    var bits = [];
    if (w.t_mean != null) bits.push(L("平均气温 " + w.t_mean + "℃", "mean " + w.t_mean + "°C"));
    if (w.rain_sum != null) bits.push(L("累计降雨 " + w.rain_sum + " 毫米", "rain " + w.rain_sum + " mm"));
    if (w.wet_days != null) bits.push(L("湿润日 " + w.wet_days + " 天", w.wet_days + " wet days"));
    return bits.join("；") || "—";
  }

  function trendChart(risk, r) {
    r = r || {};
    var curve = risk.s_curve || [];
    if (curve.length < 2) return "";
    var W = 560, pl = 34, pr = 12, pt = 10, pb = 26;
    // 矮窗口给最小图高（配合 <=700 的紧凑字号），常规窗口尽量把剩余空间给图表
    var vh = window.innerHeight || 800;
    var H = vh <= 700 ? 120 : Math.max(150, Math.min(340, vh - 610));
    var compact = H <= 150;
    var n = curve.length - 1;
    var base = risk.projection_start || (r.created_at ? String(r.created_at).slice(0, 10) : "");
    var days = r.weather_days || [];
    var w = risk.weather || {};
    var fdays = null;
    if (w.forecast_days != null) fdays = Number(w.forecast_days);
    else if (w.extended_days != null) fdays = n - Number(w.extended_days);
    var hasExt = fdays != null && fdays > 0 && fdays < n;
    var th = Number(risk.theta);
    var s0v = risk.s0 != null ? Number(risk.s0) : Number(curve[0]);
    var trueCross = !!risk.crossed && risk.day != null && risk.day > 0 && risk.day <= n &&
      isFinite(th) && th > 0 && isFinite(s0v) && s0v < th - 1e-9;

    function X(i) { return pl + i * (W - pl - pr) / Math.max(1, n); }
    function Y(v) { return H - pb - Math.max(0, Math.min(1, Number(v) || 0)) * (H - pt - pb); }
    function dateAt(i) { return addDays(base, i) || ""; }

    var title = L("未来 " + n + " 天病害趋势", n + "-day disease trend");
    var s = '<div class="dx-chart"><svg viewBox="0 0 ' + W + " " + H + '" role="img" aria-label="' +
      esc(title + "；" + L("前 " + (hasExt ? fdays : n) + " 天由预报驱动",
        "first " + (hasExt ? fdays : n) + " days forecast-driven") +
        (hasExt ? "，" + L("后 " + (n - fdays) + " 天按均值延伸", "last " + (n - fdays) + " days extrapolated") : "")) + '">';

    (compact ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1]).forEach(function (g) {
      var y = Y(g).toFixed(1);
      s += '<line x1="' + pl + '" y1="' + y + '" x2="' + (W - pr) + '" y2="' + y + '" class="dx-grid-line"/>' +
        '<text x="4" y="' + (Number(y) + 3).toFixed(1) + '" class="dx-axis">' + g.toFixed(2) + "</text>";
    });
    var step = compact ? Math.max(5, Math.ceil(n / 5)) : (n > 20 ? 5 : (n > 10 ? 3 : 1));
    var ticks = [];
    for (var d = 0; d <= n; d += step) ticks.push(d);
    if (ticks[ticks.length - 1] !== n) ticks.push(n);
    ticks.forEach(function (d) {
      s += '<text x="' + X(d).toFixed(1) + '" y="' + (H - 12) + '" class="dx-axis" text-anchor="middle">' + d + "</text>";
    });
    if (base) {
      s += '<text x="' + pl + '" y="' + (H - 2) + '" class="dx-axis" text-anchor="start">' + esc(base) + "</text>";
    }
    var endDate = dateAt(n);
    if (endDate) {
      s += '<text x="' + (W - pr) + '" y="' + (H - 2) + '" class="dx-axis" text-anchor="end">' + esc(endDate) + "</text>";
    }

    if (hasExt) {
      var dx = X(fdays).toFixed(1);
      // 第 14 天阶段分界：标签压在图底，远离阈值线与曲线
      s += '<line x1="' + dx + '" y1="' + pt + '" x2="' + dx + '" y2="' + (H - pb) +
        '" class="dx-divider"/><text x="' + (Number(dx) + 4).toFixed(1) + '" y="' + (H - pb - 11) +
        '" class="dx-div-label" text-anchor="start">' +
        esc(L("延伸预测起点", "extrapolated from here")) + "</text>";
    }

    if (isFinite(th) && th > 0 && th <= 1) {
      var ty = Y(th).toFixed(1);
      // 标签统一靠左放在阈值线下方，避开右侧末端点与日期
      var ly = Math.min(H - pb - 3, Number(ty) + 11).toFixed(1);
      var lx = pl + 2;
      s += '<line x1="' + pl + '" y1="' + ty + '" x2="' + (W - pr) + '" y2="' + ty +
        '" class="dx-threshold"/>' +
        '<text x="' + lx + '" y="' + ly + '" class="dx-th-label" text-anchor="start">' +
        esc(L("干预阈值 ", "Threshold ") + th.toFixed(2)) + "</text>";
    }

    var k = hasExt ? fdays : n;
    var ptsA = curve.slice(0, k + 1).map(function (v, i) {
      return X(i).toFixed(1) + "," + Y(v).toFixed(1);
    }).join(" ");
    s += '<polyline points="' + ptsA + '" class="dx-curve-forecast"/>';
    if (hasExt) {
      var ptsB = curve.slice(k).map(function (v, i) {
        return X(k + i).toFixed(1) + "," + Y(v).toFixed(1);
      }).join(" ");
      s += '<polyline points="' + ptsB + '" class="dx-curve-ext"/>';
    }
    s += '<circle cx="' + X(0).toFixed(1) + '" cy="' + Y(curve[0]).toFixed(1) +
      '" r="3.6" class="dx-current-dot"><title>' +
      esc(L("当前 ", "Current ") + Number(curve[0]).toFixed(3)) + "</title></circle>";

    // 末端标记：矮图只保留点，文字交给 x 轴日期，避免重叠
    if (!trueCross || risk.day !== n) {
      var ey = Y(curve[n]).toFixed(1);
      s += '<circle cx="' + X(n).toFixed(1) + '" cy="' + ey +
        '" r="3" class="dx-event-dot"><title>' +
        esc(L("第 " + n + " 天 ", "Day " + n + " ") + Number(curve[n]).toFixed(3)) + "</title></circle>" +
        (compact ? "" : '<text x="' + (X(n) - 6).toFixed(1) + '" y="' + (Number(ey) - 8).toFixed(1) +
          '" class="dx-axis" text-anchor="end">' + esc(L("第 " + n + " 天", "day " + n)) + "</text>");
    }

    if (trueCross) {
      var ex = X(risk.day).toFixed(1);
      if (risk.day < n) {
        s += '<line x1="' + ex + '" y1="' + pt + '" x2="' + ex + '" y2="' + (H - pb) + '" class="dx-event-line"/>' +
          '<text x="' + ex + '" y="' + (pt + 14) + '" class="dx-axis" text-anchor="middle">' +
          esc(L("第 " + risk.day + " 天越线 " + Number(curve[risk.day]).toFixed(2),
            "day " + risk.day + " cross " + Number(curve[risk.day]).toFixed(2))) + "</text>";
      } else {
        s += '<text x="' + (W - pr) + '" y="' + (pt + 14) + '" class="dx-axis" text-anchor="end">' +
          esc(L("第 " + risk.day + " 天越线 " + Number(curve[risk.day]).toFixed(2),
            "day " + risk.day + " cross " + Number(curve[risk.day]).toFixed(2))) + "</text>";
      }
      s += '<circle cx="' + ex + '" cy="' + Y(curve[risk.day]).toFixed(1) +
        '" r="3.2" class="dx-event-dot"/>';
    }

    var bw = (W - pl - pr) / Math.max(1, n + 1);
    curve.forEach(function (v, i) {
      var wd = days[i] || {};
      var wx = [];
      if (wd.t_max != null) wx.push(L("最高 ", "max ") + wd.t_max + "℃");
      if (wd.t_min != null) wx.push(L("最低 ", "min ") + wd.t_min + "℃");
      if (wd.rain != null) wx.push(L("降雨 ", "rain ") + wd.rain + "mm");
      if (wd.rh != null) wx.push(L("湿度 ", "RH ") + wd.rh + "%");
      var ext = (hasExt && i > fdays) || !!wd.extended;
      var tip = L("第 " + i + " 天", "Day " + i) + (dateAt(i) ? " · " + dateAt(i) : "") +
        " · " + L("推演值 ", "value ") + Number(v).toFixed(3) +
        (ext ? " · " + L("延伸段", "extrapolated") : "") +
        (wx.length ? " · " + wx.join(" · ") : "");
      s += '<rect x="' + (X(i) - bw / 2).toFixed(1) + '" y="' + pt + '" width="' + bw.toFixed(1) +
        '" height="' + (H - pt - pb) + '" class="dx-hit" data-i="' + i + '" data-date="' + esc(dateAt(i)) +
        '" data-v="' + Number(v).toFixed(3) + '" data-ext="' + (ext ? "1" : "") +
        '" data-wx="' + esc(wx.join(" · ")) + '">' +
        "<title>" + esc(tip) + "</title></rect>";
    });
    s += "</svg><div class=\"dx-tip hidden\"></div></div>";
    return s;
  }

  function bindChartTips(root) {
    var chart = root && root.querySelector ? root.querySelector(".dx-chart") : null;
    if (!chart) return;
    var tip = chart.querySelector(".dx-tip");
    var hits = chart.querySelectorAll(".dx-hit");
    if (!tip || !hits.length) return;
    function show(ev) {
      var rect = chart.getBoundingClientRect();
      var x = ev.clientX - rect.left;
      var y = ev.clientY - rect.top;
      var date = this.getAttribute("data-date") || "";
      var v = this.getAttribute("data-v") || "";
      var wx = this.getAttribute("data-wx") || "";
      var ext = this.getAttribute("data-ext") === "1";
      tip.innerHTML = "<b>" + esc(L("第 ", "Day ") + this.getAttribute("data-i") + L(" 天", "")) +
        (date ? " · " + esc(date) : "") + "</b><br>" +
        esc(L("推演值 ", "Projected ") + v) + (wx ? "<br>" + esc(wx) : "") +
        (ext ? "<br>" + esc(L("延伸段（按末段均值）", "extrapolated (recent mean)")) : "");
      tip.classList.remove("hidden");
      tip.style.left = Math.max(50, Math.min(rect.width - 50, x)) + "px";
      tip.style.top = Math.max(30, y - 8) + "px";
    }
    function hide() { tip.classList.add("hidden"); }
    Array.prototype.forEach.call(hits, function (h) {
      h.addEventListener("mouseenter", show);
      h.addEventListener("mousemove", show);
      h.addEventListener("mouseleave", hide);
    });
  }

  // 智能预警：流式文本，不用卡片；内容与基础清单区分（判断/优先级/升级信号）
  function openAnalysis(r) {
    C.openModal(
      '<div class="an-modal an-chat">' +
        '<div class="an-head"><div><div class="dx-eyebrow">' + esc(L("本次诊断", "This diagnosis")) + "</div>" +
        '<h3>' + esc(L("智能预警", "Smart warning")) + "</h3>" +
        '<p id="anMeta">' + esc(L("记录 #" + r.id, "Record #" + r.id)) + " · " +
        esc(cropLabel(r.crop)) + " · " + esc(r.disease_name || r.disease_class || "") + " · " +
        esc(stateText(r.state_band)) + "</p></div>" +
        '<button class="an-close" id="anClose" aria-label="' + esc(L("关闭", "Close")) + '">×</button></div>' +
        '<div class="an-stream" id="anStream"></div>' +
        '<form class="an-compose" id="anForm">' +
          '<input id="anQ" autocomplete="off" aria-label="' + esc(L("追问", "Follow-up")) + '">' +
          '<button class="btn primary" type="submit">' + esc(L("发送", "Send")) + "</button>" +
        "</form>" +
      "</div>",
      function (m) {
        m.classList.add("wide");
        m.classList.add("an-chat");
        var close = m.querySelector("#anClose");
        if (close) close.onclick = function () { C.closeModal(); };
        var form = m.querySelector("#anForm");
        if (form) form.onsubmit = function (ev) {
          ev.preventDefault();
          var input = m.querySelector("#anQ");
          var q = input ? input.value.trim() : "";
          if (!q) return;
          input.value = "";
          anAsk(m, r, q);
        };
        anAsk(m, r, "");
      });
  }

  function anPushMsg(stream, role, label) {
    var wrap = document.createElement("div");
    wrap.className = "an-msg " + role;
    wrap.innerHTML = '<div class="an-msg-hd"><span>' + esc(label) + "</span></div>" +
      '<div class="an-msg-body streaming"></div>';
    stream.appendChild(wrap);
    return wrap.querySelector(".an-msg-body");
  }

  async function anAsk(m, r, q) {
    var stream = m.querySelector("#anStream");
    if (!stream) return;
    var isFollow = !!q;
    if (isFollow) {
      anPushMsg(stream, "user", L("你", "You")).textContent = q;
    }
    var body = anPushMsg(stream, "ai",
      isFollow ? L("智能预警 · 追问", "Smart warning · follow-up") : L("预警判断", "Assessment"));
    stream.scrollTop = stream.scrollHeight;
    // 同 core.js：cookie 是当前值，内存 csrf 只作兜底（避免多标签页互相覆盖后 403）
    var csrf = (document.cookie.match(/cg_csrf=([^;]+)/) || [])[1] ||
      (C.state && C.state.csrf) || "";
    try {
      var res = await fetch("/api/e2/analyze/stream", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ diagnosis_id: r.id, question: q || "" })
      });
      if (!res.ok || !res.body) {
        var txt = await res.text();
        throw new Error((txt || "").slice(0, 160) || L("请求失败", "Request failed"));
      }
      var reader = res.body.getReader();
      var dec = new TextDecoder();
      var buf = "";
      while (true) {
        var step = await reader.read();
        if (step.done) break;
        buf += dec.decode(step.value, { stream: true });
        var idx;
        while ((idx = buf.indexOf("\n\n")) >= 0) {
          var chunk = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          var line = chunk.split("\n").filter(function (l) { return l.indexOf("data:") === 0; })[0];
          if (!line) continue;
          var obj;
          try { obj = JSON.parse(line.slice(5).trim()); } catch (e2) { continue; }
          if (obj.type === "delta" && obj.text) {
            body.textContent += obj.text;
            stream.scrollTop = stream.scrollHeight;
          } else if (obj.type === "error" && obj.text) {
            body.textContent += "\n" + obj.text;
          }
        }
      }
    } catch (e) {
      body.textContent = (body.textContent || "") + "\n" + (e.message || L("请求失败", "Request failed"));
    } finally {
      body.classList.remove("streaming");
      stream.scrollTop = stream.scrollHeight;
    }
  }

  function openWeatherModal(r) {
    var days = r.weather_days || [];
    var html = '<div class="an-head"><div><div class="dx-eyebrow">' + esc(L("气象证据", "Weather evidence")) + "</div>" +
      '<h3>' + esc(L("逐日气象", "Daily weather")) + "</h3><p>" +
      esc(L("Open-Meteo · 抓取于 ", "Open-Meteo · fetched ") + timeStr((r.risk || {}).fetched_at)) +
      "</p></div><button class=\"an-close\" id=\"wxWeatherClose\" aria-label=\"" + esc(L("关闭", "Close")) + "\">×</button></div>" +
      '<div class="an-body">';
    if (!days.length) {
      html += '<div class="an-empty">' + esc(L("本次没有保存逐日气象。", "No daily weather was stored.")) + "</div>";
    } else {
      html += '<table class="wx-table"><thead><tr><th>' + esc(L("日期", "Date")) + "</th><th>" +
        esc(L("最高℃", "Max℃")) + "</th><th>" + esc(L("最低℃", "Min℃")) + "</th><th>" +
        esc(L("降雨mm", "Rain mm")) + "</th><th>" + esc(L("湿度%", "RH%")) + "</th><th>" +
        esc(L("类型", "Type")) + "</th></tr></thead><tbody>" +
        days.map(function (d) {
          return "<tr><td>" + esc(d.date || "—") + "</td><td>" + esc(d.t_max == null ? "—" : d.t_max) +
            "</td><td>" + esc(d.t_min == null ? "—" : d.t_min) + "</td><td>" +
            esc(d.rain == null ? "—" : d.rain) + "</td><td>" + esc(d.rh == null ? "—" : d.rh) +
            "</td><td>" + esc(d.extended ? L("延伸", "Extended") : L("预报", "Forecast")) + "</td></tr>";
        }).join("") + "</tbody></table>" +
        '<div class="an-note">' + esc(L("延伸日由模型输入窗口末段均值延拓；预报日与延伸日不可混同。",
          "Extended days use tail means; forecast and extended days are not equivalent.")) + "</div>";
    }
    html += "</div>";
    C.openModal(html, function (m) {
      m.classList.add("wide");
      var close = m.querySelector("#wxWeatherClose");
      if (close) close.onclick = function () { C.closeModal(); };
    });
  }

  function evidenceBlock(r, risk) {
    var w = (risk && risk.weather) || {};
    var h = '<div class="stack">' +
      '<div><b>' + esc(L("识别依据", "Identification basis")) + '</b><div class="ev-sub">' +
      esc(L("图像经作物判别与分作物模型得到病种；" + "识别可信度为" + (CONF_BAND[r.confidence_band] || CONF_BAND.unknown)[0] + "。",
        "The image passed crop routing and a per-crop classifier; confidence band: " +
        (CONF_BAND[r.confidence_band] || CONF_BAND.unknown)[1] + ".")) + "</div></div>" +
      '<div><b>' + esc(L("环境依据", "Environmental basis")) + '</b><div class="ev-sub">' +
      esc(risk && risk.ok && w.window_days
        ? L("采用未来 " + w.window_days + " 天气窗口（含 " + w.extended_days + " 天延伸），平均气温 " +
            (w.t_mean == null ? "—" : w.t_mean) + "℃，累计降雨 " + (w.rain_sum == null ? "—" : w.rain_sum) + " 毫米。",
            "Uses a " + w.window_days + "-day weather window (" + w.extended_days +
            " extended), mean temperature " + (w.t_mean == null ? "—" : w.t_mean) +
            "°C, cumulative rain " + (w.rain_sum == null ? "—" : w.rain_sum) + " mm.")
        : L("本次未取得可用气象序列，未来风险只能基于当前状态或无法评估。",
            "No usable weather series; future risk is state-only or not assessed.")) + "</div></div>" +
      '<div><b>' + esc(L("参数依据", "Parameter basis")) + '</b><div class="ev-sub">' +
      esc(L("当前状态由严重度输出与病种干预阈值比较分档；病种环境参数来自可追溯的文献参数表。",
        "Current state is banded by comparing severity output with the disease threshold; parameters come from the traceable parameter table.")) +
      "</div></div></div>";

    h += '<div class="mt12">' +
      kv(L("严重度输出", "Severity output"), esc(r.s0 == null ? "—" : Number(r.s0).toFixed(4))) +
      (r.severity == null ? "" : kv(L("专家分级（0/1/3）", "Expert grade (0/1/3)"), esc(r.severity))) +
      kv(L("干预阈值", "Threshold"), esc(risk && risk.theta != null ? Number(risk.theta).toFixed(4) : "—")) +
      kv(L("状态比", "State ratio"), esc(risk && risk.r_state != null ? Number(risk.r_state).toFixed(3) : "—")) +
      kv(L("病斑面积占比", "Lesion area share"), esc(r.lad == null ? "—" : (Number(r.lad) * 100).toFixed(2) + "%")) +
      kv(L("病斑数", "Lesion count"), esc(r.lesion_count == null ? "—" : r.lesion_count)) +
      kv(L("平均病斑面积（相对指标，无量纲）", "Mean lesion area (relative)"), esc(r.mean_lesion_area == null ? "—" : Number(r.mean_lesion_area).toFixed(6))) +
      kv(L("颜色对比（相对指标，无量纲）", "Colour contrast (relative)"), esc(r.color_contrast == null ? "—" : Number(r.color_contrast).toFixed(2))) +
      kv(L("模型版本", "Model version"), esc(r.model_version || "—")) +
      kv(L("严重度模型版本", "Severity model"), esc(r.severity_model_version || "—")) +
      kv(L("阈值参数版本", "Threshold version"), esc(r.theta_version || "—")) +
      kv(L("环境参数版本", "Parameter version"), esc(r.param_version || "—")) +
      kv(L("知识库版本", "Knowledge base"), esc(r.kb_version || "—")) +
      kv(L("记录号", "Record"), '<span class="mono">' + esc(r.id) + "</span>") +
      "</div>";

    var days = r.weather_days || [];
    if (days.length) {
      h += '<div class="mt12"><b>' +
        esc(L("逐日天气（预报 " + r.weather_window.forecast_days + " 天 + 延伸 " + r.weather_window.extended_days + " 天）",
          "Daily weather (" + r.weather_window.forecast_days + " forecast + " + r.weather_window.extended_days + " extended)")) +
        "</b>" + C.table([L("日期", "Date"), L("最高℃", "Max"), L("最低℃", "Min"), L("降雨mm", "Rain"), L("湿度%", "RH"), L("类型", "Type")],
          days.map(function (x) {
            return { cells: [esc(x.date), esc(x.t_max), esc(x.t_min), esc(x.rain), esc(x.rh),
              x.extended ? esc(L("延伸", "Extended")) : esc(L("预报", "Forecast"))] };
          })) + "</div>";
    } else {
      h += '<div class="ev-sub mt12">' +
        esc(L("本次未保存逐日天气（未取得气象数据）。", "No daily weather was stored for this record.")) + "</div>";
    }
    return h;
  }

  async function loadAdvice(id) {
    var box = document.getElementById("advBox");
    if (box) box.innerHTML = C.loading(L("生成中", "Generating"));
    try {
      var a = await C.post("/api/e2/advice", { diagnosis_id: id });
      renderAdvice(box, a);
    } catch (e) {
      if (box) box.innerHTML = C.errorBox(e.message);
    }
  }
  var CIRCLED = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧"];
  function secTitle(i, title) { return (CIRCLED[i] || (i + 1) + ".") + " " + title; }
  function renderAdvice(box, a) {
    if (!box) return;
    var secs = a.sections || [];
    if (!secs.length) {
      box.innerHTML = '<div class="lead">' + esc(a.content || "") + "</div>";
      return;
    }
    box.innerHTML = '<div class="stack">' + secs.map(function (s, i) {
      return '<div><b>' + esc(secTitle(i, s.title)) + '</b><div class="ev-sub">' +
        esc(s.body || "—") + "</div></div>";
    }).join("") + "</div>" +
      '<div class="ev-sub mt12">' + esc(L("建议按当前记录生成；复查间隔 " +
        (a.review_days == null ? "—" : a.review_days + " 天") + "。",
        "Generated from this record; review interval " +
        (a.review_days == null ? "—" : a.review_days + " days") + ".")) + "</div>";
  }

  /* ============================================================ 02 预警记录（只读派生） */
  var ALERT_LEVEL = {
    high: ["较高风险", "High", "urgent"],
    medium: ["需关注", "Medium", "warning"],
    low: ["低风险", "Low", "soft"]
  };
  function alertBadge(v) {
    var m = ALERT_LEVEL[v] || ["—", "—", "none"];
    return C.badge(m[2], L(m[0], m[1]));
  }
  function crossedText(it) {
    if (it.crossed == null) return "—";
    if (it.crossed) return L("第 " + it.cross_day + " 天越线", "crossed on day " + it.cross_day);
    return L("窗口内未越线", "not crossed in window");
  }

  /* 旧预警记录模块已删除：导航、页面和入口都不再暴露，只保留路由兜底。 */
  PAGES.warnings = function () { location.hash = "#/cases"; };


  /* ============================================================ 02 识别记录与跟踪 */
  PAGES.cases = async function (main, params) {
    if (params && params.case) {
      location.hash = "#/diagnose?case=" + encodeURIComponent(params.case);
      return;
    }
    var f = S.caseFilters || (S.caseFilters = { state: "", crop: "", days: "30", q: "" });
    var ST = ["crossed", "forecast", "insufficient", "rejected", "healthy"];
    main.innerHTML =
      '<div class="filter-row">' +
      field(L("结论", "Conclusion"), "csState", [{ v: "", t: L("全部", "All") }].concat(
        ST.map(function (k) { return { v: k, t: wxWord(k) }; })), f.state) +
      field(L("作物", "Crop"), "csCrop", [{ v: "", t: L("全部", "All") },
        { v: "rice", t: cropLabel("rice") }, { v: "durian", t: cropLabel("durian") },
        { v: "coffee", t: cropLabel("coffee") }, { v: "banana", t: cropLabel("banana") }], f.crop) +
      field(L("时间", "Time"), "csDays", [{ v: "7", t: L("近 7 天", "7 days") },
        { v: "30", t: L("近 30 天", "30 days") }, { v: "90", t: L("近 90 天", "90 days") },
        { v: "0", t: L("全部", "All") }], f.days) +
      '<label class="field"><span>' + esc(L("关键词", "Keyword")) +
      '</span><input class="inp" id="csQ" value="' + esc(f.q) + '" placeholder="' +
      esc(L("病种、地点或病例号", "Disease, place or case id")) + '"></label>' +
      '<button class="btn primary" id="csGo">' + esc(L("查询", "Search")) + "</button></div>" +
      '<div id="csBody">' + C.loading() + "</div>";

    document.getElementById("csGo").onclick = function () {
      S.caseFilters = {
        state: document.getElementById("csState").value,
        crop: document.getElementById("csCrop").value,
        days: document.getElementById("csDays").value,
        q: document.getElementById("csQ").value.trim()
      };
      loadCases();
    };
    loadCases();
  };

  function csStateBadge(s) {
    var kind = s === "crossed" ? "urgent" : (s === "forecast" ? "warning" : (s === "healthy" ? "soft" : "none"));
    return C.badge(kind, wxWord(s));
  }
  function csStage(s) {
    var m = { received: L("已接收", "Received"), recognized: L("已识别", "Recognised"),
      featured: L("已提特征", "Featured"), forecasted: L("已预测", "Forecasted"),
      decided: L("已决策", "Decided"), notified: L("已通知", "Notified"),
      observed: L("已观察", "Observed"), closed: L("已结案", "Closed") };
    return m[s] || s || "—";
  }
  function csDayKey(offset) {
    var d = new Date(Date.now() - offset * 86400000);
    var mm = String(d.getMonth() + 1), dd = String(d.getDate());
    return d.getFullYear() + "-" + (mm.length < 2 ? "0" + mm : mm) + "-" + (dd.length < 2 ? "0" + dd : dd);
  }

  async function loadCases() {
    var box = document.getElementById("csBody");
    if (!box) return;
    var f = S.caseFilters || {};
    box.innerHTML = C.loading();
    try {
      var d = await C.get("/api/e2/cases?" + qs({
        state: f.state || "all", crop: f.crop, days: f.days, q: f.q, limit: 100, offset: 0
      }));
      if (!d.total) {
        box.innerHTML = C.emptyBox(L("没有符合条件的记录", "No matching records"),
          L("放宽时间或结论筛选，或上传一张叶片照片。", "Widen the filters or upload a leaf image.")) +
          '<div class="actions mt12"><button class="btn primary" id="csNew">' +
          esc(L("去识别", "Go to diagnosis")) + "</button></div>";
        var nb = document.getElementById("csNew");
        if (nb) nb.onclick = function () { C.go("diagnose"); };
        return;
      }
      var sm = d.summary || {}, st = sm.by_state || {};
      var ST = ["crossed", "forecast", "insufficient", "rejected", "healthy"];
      var COL = { crossed: "#922f22", forecast: "#a8622d", insufficient: "#c9c3b4", rejected: "#6f6a60", healthy: "#456451" };
      var total = d.total || 1;
      var segs = ST.filter(function (k) { return (st[k] || 0) > 0; }).map(function (k) {
        var n = st[k] || 0;
        return '<span class="cs-seg" data-st="' + k + '" title="' + esc(wxWord(k) + " " + n + " 条") +
          '" style="width:' + (n / total * 100).toFixed(2) + '%;background:' + COL[k] + '">' +
          (n / total > 0.07 ? esc(String(n)) : "") + "</span>";
      }).join("");
      var legend = ST.map(function (k) {
        return '<button class="cs-lg" data-st="' + k + '"><i style="background:' + COL[k] + '"></i>' +
          esc(wxWord(k)) + "<b>" + (st[k] || 0) + "</b></button>";
      }).join("");
      var withP = sm.with_p30 || 0;
      var SHORT = { crossed: L("已越线", "Crossed"), forecast: L("未来预测", "Forecast"),
        insufficient: L("数据不足", "Insufficient"), rejected: L("识别未通过", "Not identified"),
        healthy: L("健康", "Healthy") };
      var tiles = ST.map(function (k) {
        var n = st[k] || 0;
        return '<button class="cs-tile' + (S.caseFilters.state === k ? " on" : "") + '" data-st="' + k + '">' +
          '<b style="color:' + COL[k] + '">' + n + "</b><span>" + esc(SHORT[k]) + "</span>" +
          '<i>' + Math.round(n / total * 100) + "%</i></button>";
      }).join("");
      var head = '<div class="cs-sum"><div class="cs-sum-n"><b>' + d.total + "</b><span>" +
        esc(L("条记录", "records")) + "</span></div></div>" +
        '<div class="cs-states">' + tiles + "</div>";
      var table = C.table(
        [L("时间", "Time"), L("图片", "Image"), L("作物 / 病种", "Crop / disease"),
         L("结论", "Conclusion"), L("30 天越线", "30-day crossing"), L("当前 / 判定线", "Now / threshold"),
         L("处理阶段", "Stage"), L("操作", "Action")],
        d.items.map(function (r) {
          var p30 = r.wstate === "forecast" && r.p30 != null
            ? '<b class="mono">' + Math.round(Number(r.p30) * 100) + "%</b>" : "—";
          var ratio = r.s0 == null ? "—" : '<span class="mono">' + Number(r.s0).toFixed(2) +
            (r.theta == null ? "" : " / " + Number(r.theta).toFixed(2)) + "</span>";
          return {
            attr: ' data-id="' + esc(r.case_id) + '" style="cursor:pointer"',
            cells: [
              esc(timeStr(r.created_at)),
              (r.thumb ? '<img src="/api/e2/uploads/' + encodeURIComponent(r.thumb) +
                '" alt="" loading="lazy" style="width:44px;height:44px;object-fit:cover;border:1px solid var(--line);border-radius:2px">' : "—"),
              '<div><b>' + esc(r.disease_zh || "未确认病害") + '</b><div class="ev-sub">' +
                esc(cropLabel(r.crop)) + "</div></div>",
              csStateBadge(r.wstate),
              p30,
              ratio,
              esc(csStage(r.stage)),
              '<button class="btn ghost" data-open="' + esc(r.case_id) + '">' +
                esc(L("打开工作台", "Open workbench")) + "</button>"
            ]
          };
        }));
      box.innerHTML = head + table;
      box.querySelectorAll("[data-st]").forEach(function (el) {
        el.onclick = function () {
          var s = el.getAttribute("data-st");
          S.caseFilters.state = (S.caseFilters.state === s ? "" : s);
          var sel = document.getElementById("csState");
          if (sel) sel.value = S.caseFilters.state;
          loadCases();
        };
      });
      box.querySelectorAll("[data-open]").forEach(function (b) {
        b.onclick = function (e) {
          e.stopPropagation();
          openCaseDrawer(b.getAttribute("data-open"));
        };
      });
      box.querySelectorAll("tr[data-id]").forEach(function (tr) {
        tr.onclick = function () { openCaseDrawer(tr.getAttribute("data-id")); };
      });
    } catch (e) {
      box.innerHTML = C.errorBox(e.message);
    }
  }

  function openCaseDrawer(id) {
    if (!id) return;
    C.openDrawer('<div class="wx-drawer"><div id="wxRoot"></div></div>');
    renderWarning({ case_id: id }, document.getElementById("wxRoot"));
  }

  async function openRecord(id) {
    C.openDrawer(C.loading());
    var d;
    try { d = await C.get("/api/e2/diagnoses/" + encodeURIComponent(id)); }
    catch (e) { C.openDrawer(C.errorBox(e.message)); return; }
    var risk = d.risk || {};
    var w = risk.weather || {};
    var h = "<h3>" + esc(L("识别记录", "Record")) + ' <span class="mono">#' + esc(d.id) + "</span></h3>" +
      (d.has_image ? '<div class="task-img"><img src="/api/e2/uploads/' + encodeURIComponent(d.thumbnail) + '" alt=""></div>' : "") +
      kv(L("时间", "Time"), esc(timeStr(d.created_at))) +
      kv(L("作物", "Crop"), esc(cropLabel(d.crop))) +
      kv(L("病种", "Disease"), diseaseCell(d)) +
      kv(L("地点", "Location"), esc(d.place_name || L("未提供", "Not provided"))) +
      kv(L("拍摄日期", "Capture date"), esc(d.capture_date || "—") +
        (d.capture_date ? " · " + esc(captureSourceText(d.capture_date_source)) : "")) +
      kv(L("当前状态", "Current state"), stateBadge(d.state_band)) +
      kv(L("未来风险", "Future risk"), futureRiskBadge(d) +
        (d.risk_state_only ? ' <span class="ev-sub">' + esc(L("仅基于当前状态", "State only")) + "</span>" : "")) +
      kv(L("评估周期", "Window"), esc(d.assessment_days == null ? "—" : L(d.assessment_days + " 天", d.assessment_days + " d"))) +
      kv(L("复查日期", "Review due"), esc(d.review_due || "—")) +
      kv(L("识别可信度", "Confidence"), confBadge(d.confidence_band) + " " + esc(triageText(d.triage)));

    if (risk.level) {
      var lv = ALERT_LEVEL[risk.level];
      h += '<div class="actions mt12"><button class="btn ghost" id="recAlert">' +
        esc(L("查看关联预警（" + (lv ? lv[0] : risk.level) + "）",
          "Open linked alert (" + (lv ? lv[1] : risk.level) + ")")) + "</button></div>";
    }

    /* 记录时的推演（历史回看，曲线来自 risk_json 快照；统一为 30 天事件窗口） */
    var hz = horizonDays(risk);
    h += '<div class="mt12"><b>' + esc(hz
      ? L("未来 " + hz + " 天推演（记录时）", hz + "-day projection (as recorded)")
      : L("记录时的未来推演", "Projection stored with the record")) + "</b>";
    if (risk.ok) {
      h += kv(L("风险等级", "Risk level"), futureRiskBadge(d) +
          (d.risk_state_only ? ' <span class="ev-sub">' + esc(L("仅基于当前状态", "State only")) + "</span>" : "")) +
        kv(L("阈值判断", "Threshold"), esc(thresholdText(risk, d.created_at))) +
        kv(L("主要依据", "Basis"), esc(basisText(risk, w))) +
        kv(L("参数证据", "Parameter evidence"),
          esc(risk.evidence === "weak" ? L("较弱（结论已按规则封顶）", "Weak (capped by rule)")
            : L("较强", "Strong")));
      var chart = trendChart(risk, d);
      if (chart) {
        h += '<div class="mt12">' + chart + '</div><div class="ev-sub">' +
          esc(L("曲线为记录当时按当前严重程度、病种参数与当地天气推演的结果，不是发生可能性的估计。",
            "The curve is the conditional projection stored with the record; it is not an occurrence estimate.")) +
          "</div>";
      }
    } else {
      h += '<div class="ev-sub">' +
        esc(L("该记录没有可用的推演结果（原因：" + reasonText(risk.reason) + "）。",
          "No projection stored for this record.")) + "</div>";
    }
    h += "</div>";

    /* 版本 */
    var v = d.versions || {};
    h += '<div class="mt12"><b>' + esc(L("版本", "Versions")) + "</b>" +
      kv(L("识别模型", "Classifier"), esc(d.model_version || "—")) +
      kv(L("严重度模型", "Severity"), esc(v.severity_model_version || "—")) +
      kv(L("阈值参数", "Threshold"), esc(v.theta_version || "—")) +
      kv(L("环境参数", "Parameters"), esc(v.param_version || "—")) +
      kv(L("知识库", "Knowledge"), esc(v.kb_version || "—")) +
      (d.record_note ? '<div class="ev-sub">' + esc(d.record_note) + "</div>" : "") + "</div>";

    /* 天气分段 */
    if ((d.weather_days || []).length) {
      h += '<div class="mt12"><b>' + esc(L("逐日天气", "Daily weather")) + '</b><div class="ev-sub">' +
        esc(L("预报 " + d.weather_window.forecast_days + " 天 + 延伸 " + d.weather_window.extended_days + " 天",
          d.weather_window.forecast_days + " forecast + " + d.weather_window.extended_days + " extended")) +
        "</div>" + C.table([L("日期", "Date"), L("最高℃", "Max"), L("最低℃", "Min"), L("降雨mm", "Rain"), L("类型", "Type")],
          d.weather_days.map(function (x) {
            return { cells: [esc(x.date), esc(x.t_max), esc(x.t_min), esc(x.rain),
              x.extended ? esc(L("延伸", "Extended")) : esc(L("预报", "Forecast"))] };
          })) + "</div>";
    }

    /* 建议 */
    h += '<div class="mt12"><b>' + esc(L("防治建议", "Advice")) + "</b><div id=\"recAdv\">";
    if (d.advice && d.advice.sections) {
      h += '<div class="stack">' + d.advice.sections.map(function (s, i) {
        return "<div><b>" + esc(secTitle(i, s.title)) + '</b><div class="ev-sub">' + esc(s.body || "—") + "</div></div>";
      }).join("") + "</div>";
    } else if (d.advice && d.advice.content) {
      h += '<div class="ev-sub">' + esc(d.advice.content) + "</div>";
    } else {
      h += '<div class="ev-sub">' + esc(L("还没有生成建议。", "No advice yet.")) + "</div>";
    }
    h += '</div><div class="actions mt12"><button class="btn primary" id="recAdvBtn">' +
      esc(L("生成建议", "Generate advice")) + "</button></div></div>";

    /* 跟踪 */
    h += '<div class="mt12"><b>' + esc(L("跟踪序列", "Track")) + '</b><div id="recTrack">';
    if (d.track_id) h += '<div class="ev-sub">' + esc(L("加载中", "Loading")) + "</div>";
    else h += '<div class="ev-sub">' + esc(L("未加入跟踪序列。", "Not in a tracking series.")) + "</div>";
    h += "</div></div>";

    C.openDrawer(h);
    var ab = document.getElementById("recAlert");
    if (ab) ab.onclick = function () { openAlert(d.id); };
    document.getElementById("recAdvBtn").onclick = async function () {
      var box = document.getElementById("recAdv");
      box.innerHTML = C.loading();
      try {
        var a = await C.post("/api/e2/advice", { diagnosis_id: d.id });
        if (a.sections) {
          box.innerHTML = '<div class="stack">' + a.sections.map(function (s, i) {
            return "<div><b>" + esc(secTitle(i, s.title)) + '</b><div class="ev-sub">' + esc(s.body || "—") + "</div></div>";
          }).join("") + "</div>";
        } else {
          box.innerHTML = '<div class="ev-sub">' + esc(a.content || "") + "</div>";
        }
      } catch (e) { box.innerHTML = C.errorBox(e.message); }
    };
    if (d.track_id) loadTrack(d.track_id);
  }

  async function loadTrack(tid) {
    var box = document.getElementById("recTrack");
    if (!box) return;
    try {
      var d = await C.get("/api/e2/tracks/" + encodeURIComponent(tid));
      if (!d.points.length) { box.innerHTML = '<div class="ev-sub">' + esc(L("该序列还没有时点。", "No points yet.")) + "</div>"; return; }
      box.innerHTML = C.table([L("时间", "Time"), L("作物", "Crop"), L("病种", "Disease"), L("状态", "Status"), L("风险等级", "Risk level")],
        d.points.map(function (p) {
          return { cells: [esc(timeStr(p.created_at)), esc(cropLabel(p.crop)), esc(p.disease_class),
            esc(diagStatusText(p.status)), esc(levelShort(p.level))] };
        })) + '<div class="ev-sub">' + esc(L("时点按记录顺序排列，不推断为同一植株。",
          "Points are ordered by record; not inferred to be the same plant.")) + "</div>";
    } catch (e) {
      box.innerHTML = C.errorBox(e.message);
    }
  }

  /* ============================================================ 03 知识管理 */
  function verifyBadge(s) {
    return s === "verified" ? C.badge("soft", L("已核实", "Verified"))
      : C.badge("none", L("待核实", "Unverified"));
  }
  function kbName(k) {
    if (k.disease_name && k.disease_name !== k.class_code) return esc(k.disease_name);
    return '<span class="mono">' + esc(k.class_code) + "</span> " +
      '<span class="tag">' + esc(L("中文名待补", "Name pending")) + "</span>";
  }

  PAGES.audit = async function (main) {
    if (!needAdmin()) return;
    var f = S.kbFilters || (S.kbFilters = { q: "", status: "" });
    main.innerHTML =
      '<div class="filter-row"><label class="field"><span>' + esc(L("搜索", "Search")) +
      '</span><input class="inp" id="kbQ" value="' + esc(f.q) + '" placeholder="' +
      esc(L("作物、代码或症状", "Crop, code or symptom")) + '"></label>' +
      field(L("核实状态", "Verification"), "kbStatus", [{ v: "", t: L("全部", "All") },
        { v: "verified", t: L("已核实", "Verified") },
        { v: "unverified", t: L("待核实", "Unverified") }], f.status) +
      '<button class="btn primary" id="kbGo">' + esc(L("筛选", "Filter")) + "</button></div>" +
      '<div id="kbCov" class="mt12"></div>' +
      '<div id="kbBody">' + C.loading() + "</div>";

    document.getElementById("kbGo").onclick = function () {
      S.kbFilters = { q: document.getElementById("kbQ").value.trim(),
        status: document.getElementById("kbStatus").value };
      loadKb();
    };
    document.getElementById("kbQ").onkeydown = function (e) { if (e.key === "Enter") loadKb(); };
    loadKbCoverage();
    loadKb();
  };


  /* 知识覆盖矩阵：53 个上线类目逐类回答“症状/防治/来源/核实有没有”，
     并按“病例量 × 缺口数”排最该补的 10 类。 */
  async function loadKbCoverage() {
    var box = document.getElementById("kbCov");
    if (!box) return;
    box.innerHTML = C.loading();
    try {
      var d = await C.get("/api/e2/knowledge/matrix");
      var items = d.items || [];
      if (!items.length) { box.innerHTML = ""; return; }
      var gaps = items.slice(0, 10);
      var gapHtml = gaps.map(function (x, i) {
        return '<div class="kb-gap" data-kbcode="' + esc(x.class_code) + '">' +
          '<span class="kb-gap-n">' + (i + 1) + "</span>" +
          "<div><b>" + esc(x.name_zh || x.class_code) + "</b>" +
          '<div class="ev-sub">' + esc(cropLabel(x.crop)) + "</div></div>" +
          '<button class="btn ghost" data-kbnew="' + esc(x.class_code) + '">' +
          esc(x.missing.length ? L("补录", "Fill") : L("查看", "View")) + "</button></div>";
      }).join("");
      var rows = items.map(function (x) {
        var cell = function (ok) {
          return '<span class="kb-ck ' + (ok ? "on" : "off") + '">' + (ok ? "✓" : "—") + "</span>";
        };
        return {
          attr: ' data-kbcode="' + esc(x.class_code) + '" style="cursor:pointer"',
          cells: [esc(x.name_zh || "—"), esc(cropLabel(x.crop)),
            cell(x.has_source), verifyBadge(x.verified ? "verified" : "unverified")]
        };
      });
      box.innerHTML = panel(L("覆盖与缺口", "Coverage and gaps"),
        '<div class="kb-gap-title">' + esc(L("推荐补充的类型", "Suggested entries")) + "</div>" +
        '<div class="kb-gaps">' + gapHtml + "</div>" +
        '<details class="mt12"><summary>' + esc(L("展开全部", "Show all") + " " + d.total + " " + L("类", "classes")) +
        "</summary><div style=\"max-height:360px;overflow:auto\">" + C.table([L("名称", "Name"), L("作物", "Crop"),
          L("来源", "Source"), L("核实", "Verified")], rows) + "</div></details>");
      box.querySelectorAll("[data-kbcode]").forEach(function (el) {
        el.onclick = function () {
          var code = el.getAttribute("data-kbcode");
          var sel = document.getElementById("kbQ");
          S.kbFilters = { q: code, status: "" };
          if (sel) sel.value = code;
          loadKb();
          var kb = document.getElementById("kbBody");
          if (kb) kb.scrollIntoView({ behavior: "smooth", block: "start" });
        };
      });
      box.querySelectorAll("[data-kbnew]").forEach(function (b) {
        b.onclick = function (e) {
          e.stopPropagation();
          var code = b.getAttribute("data-kbnew");
          var hit = items.filter(function (x) { return x.class_code === code; })[0] || {};
          openKbNew(hit);
        };
      });
    } catch (e) {
      box.innerHTML = C.errorBox(e.message);
    }
  }

  function openKbNew(meta) {
    meta = meta || {};
    var h = "<h3>" + esc(L("补录知识条目", "Add knowledge")) + "</h3>" +
      kv(L("类目", "Class"), '<span class="mono">' + esc(meta.class_code || "") + "</span>") +
      kv(L("中文名 / 作物", "Name / crop"), esc((meta.name_zh || "") + " · " + cropLabel(meta.crop))) +
      '<div class="stack mt12">' +
      '<label class="field"><span>' + esc(L("症状", "Symptoms")) +
      '</span><textarea class="inp" id="knSym" rows="3" placeholder="' +
      esc(L("典型病斑、部位、与相似病害的区别", "Typical lesions, organ, key differences")) + '"></textarea></label>' +
      '<label class="field"><span>' + esc(L("防治 / 养护", "Management")) +
      '</span><textarea class="inp" id="knPrev" rows="3" placeholder="' +
      esc(L("农业措施优先；药剂只写按登记药剂，不写剂量", "Cultural measures first; no dosage")) + '"></textarea></label>' +
      '<label class="field"><span>' + esc(L("来源", "Source")) +
      '</span><input class="inp" id="knSrc" placeholder="' +
      esc(L("文献、推广站或田间调查；不填则保持待核实", "Reference; leave blank to stay unverified")) + '"></label>' +
      '<div class="ev-sub">' + esc(L("保存后状态为待核实；核实需管理员在条目里单独确认。",
        "Saved as unverified; confirm separately in the entry.")) + "</div>" +
      '<div class="actions"><button class="btn primary" id="knSave">' + esc(L("保存", "Save")) +
      '</button><button class="btn" id="knCancel">' + esc(L("取消", "Cancel")) + "</button></div></div>";
    C.openDrawer(h);
    document.getElementById("knCancel").onclick = function () { C.closeDrawer(); };
    document.getElementById("knSave").onclick = async function () {
      var btn = document.getElementById("knSave");
      btn.disabled = true;
      try {
        await C.post("/api/e2/kb", {
          crop: meta.crop || "", class_code: meta.class_code || "",
          symptom: document.getElementById("knSym").value.trim(),
          prevention: document.getElementById("knPrev").value.trim(),
          source_ref: document.getElementById("knSrc").value.trim()
        });
        C.closeDrawer();
        loadKbCoverage();
        loadKb();
      } catch (e) {
        btn.disabled = false;
        alert(e.message);
      }
    };
  }

  async function loadKb() {
    var box = document.getElementById("kbBody");
    if (!box) return;
    var f = S.kbFilters || {};
    box.innerHTML = C.loading();
    try {
      var d = await C.get("/api/e2/kb" + (f.q ? "?q=" + encodeURIComponent(f.q) : ""));
      var items = (d.items || []).filter(function (k) {
        return !f.status || (k.verification_status || "unverified") === f.status;
      });
      if (!items.length) {
        box.innerHTML = C.emptyBox(L("没有匹配的知识条目", "No matching entries"),
          L("换个关键词或清空核实状态再试。", "Try another keyword or clear the status filter."));
        return;
      }
      box.innerHTML = C.table(
        [L("名称", "Name"), L("作物", "Crop"), L("来源", "Source"),
         L("核实状态", "Verification"), L("更新时间", "Updated"), L("操作", "Action")],
        items.map(function (k) {
          return {
            attr: ' data-kid="' + esc(k.id) + '" style="cursor:pointer"',
            cells: [kbName(k), esc(cropLabel(k.crop)), esc(k.source_ref || "—"),
              verifyBadge(k.verification_status || "unverified"),
              esc(timeStr(k.updated_at)), '<button class="btn ghost" data-open="' + esc(k.id) +
              '">' + esc(L("查看", "View")) + "</button>"]
          };
        }));
      box.querySelectorAll("[data-open]").forEach(function (b) {
        b.onclick = function (e) { e.stopPropagation(); openKb(b.getAttribute("data-open")); };
      });
      box.querySelectorAll("tr[data-kid]").forEach(function (tr) {
        tr.onclick = function () { openKb(tr.getAttribute("data-kid")); };
      });
    } catch (e) {
      box.innerHTML = C.errorBox(e.message);
    }
  }

  async function openKb(kid) {
    C.openDrawer(C.loading());
    var d;
    try { d = await C.get("/api/e2/kb/" + encodeURIComponent(kid)); }
    catch (e) { C.openDrawer(C.errorBox(e.message)); return; }
    var k = d.item || {}, dc = d.disease || null;
    var name = (dc && dc.disease_name) || "";
    var h = "<h3>" + esc(name || k.class_code) + "</h3>" +
      kv(L("作物", "Crop"), esc(cropLabel(k.crop))) +
      kv(L("病型", "Disease type"), esc((dc && dc.disease_type) || "—")) +
      kv(L("版本", "Version"), esc(k.version || "—")) +
      kv(L("核实状态", "Verification"), verifyBadge(k.verification_status || "unverified"));

    h += '<div class="mt12"><b>' + esc(L("症状与特征", "Symptoms")) + '</b><div class="ev-sub">' +
      esc(k.symptom || L("暂无经核实描述", "No verified description")) + "</div></div>";

    h += '<div class="mt12"><b>' + esc(L("防治建议", "Management")) + '</b><div class="ev-sub">' +
      esc(k.prevention || L("暂无经核实建议", "No verified advice")) + "</div>";
    if ((d.advice || []).length) {
      h += C.table([L("等级", "Level"), L("建议", "Advice"), L("版本", "Version")],
        d.advice.map(function (a) {
          return { cells: [alertBadge(a.level === "high" ? "high" : a.level === "medium" ? "medium" : "low"),
            esc(a.advice || "—"), '<span class="mono">' + esc(a.version || "—") + "</span>"] };
        }));
    }
    h += "</div>";

    h += '<div class="mt12"><b>' + esc(L("来源信息", "Source")) + "</b>" +
      kv(L("来源", "Reference"), esc(k.source_ref || "—")) +
      kv(L("更新时间", "Updated"), esc(timeStr(k.updated_at))) +
      kv(L("最后修改人", "Last editor"), esc(k.updated_by ? "#" + k.updated_by : "—")) + "</div>";

    if ((d.related || []).length) {
      h += '<div class="mt12"><b>' + esc(L("同类其他条目", "Other entries for this class")) + "</b>" +
        '<div class="ev-sub">' + d.related.map(function (r) {
          return '#' + esc(r.id) + " · " + esc(r.source_ref || L("无来源", "no source"));
        }).join("；") + "</div></div>";
    }

    h += '<div class="mt12" id="kbEditBox"></div>' +
      '<div class="actions mt12"><button class="btn primary" id="kbEdit">' +
      esc(L("编辑条目", "Edit entry")) + "</button></div>";
    C.openDrawer(h);

    document.getElementById("kbEdit").onclick = function () {
      var box = document.getElementById("kbEditBox");
      box.innerHTML = '<div class="stack">' +
        '<label class="field"><span>' + esc(L("症状与特征", "Symptoms")) +
        '</span><textarea class="inp" id="kbSym" rows="3">' + esc(k.symptom || "") + "</textarea></label>" +
        '<label class="field"><span>' + esc(L("防治建议", "Management")) +
        '</span><textarea class="inp" id="kbPrev" rows="3">' + esc(k.prevention || "") + "</textarea></label>" +
        '<label class="field"><span>' + esc(L("来源", "Source")) +
        '</span><input class="inp" id="kbSrc" value="' + esc(k.source_ref || "") + '"></label>' +
        field(L("核实状态", "Verification"), "kbVer", [{ v: "unverified", t: L("待核实", "Unverified") },
          { v: "verified", t: L("已核实", "Verified") }], k.verification_status || "unverified") +
        '<div class="actions"><button class="btn primary" id="kbSave">' +
        esc(L("保存", "Save")) + '</button><button class="btn" id="kbCancel">' +
        esc(L("取消", "Cancel")) + "</button></div></div>";
      document.getElementById("kbCancel").onclick = function () { box.innerHTML = ""; };
      document.getElementById("kbSave").onclick = async function () {
        try {
          await C.api("/api/e2/kb/" + encodeURIComponent(kid), {
            method: "PATCH",
            body: JSON.stringify({
              symptom: document.getElementById("kbSym").value,
              prevention: document.getElementById("kbPrev").value,
              source_ref: document.getElementById("kbSrc").value,
              verification_status: document.getElementById("kbVer").value
            })
          });
          C.toast(L("已保存", "Saved"));
          loadKb();
          openKb(kid);
        } catch (e) { C.toast(e.message, true); }
      };
    };
  }

  /* ============================================================ 04/05 数据接入与资源 */
  PAGES.situation = async function (main, params) {
    if (!needAdmin()) return;
    var tab = ["resources", "quality", "tasks"].indexOf(params.tab) >= 0 ? params.tab : "resources";
    var tabs = [["resources", L("数据资源", "Resources")], ["quality", L("数据质量", "Quality")],
                ["tasks", L("处理任务", "Tasks")]];
    main.innerHTML = '<div class="tabs">' + tabs.map(function (x) {
      return '<button data-tab="' + x[0] + '" class="' + (x[0] === tab ? "on" : "") + '">' + esc(x[1]) + "</button>";
    }).join("") + '</div><div id="stBody">' + C.loading() + "</div>";
    main.querySelectorAll("[data-tab]").forEach(function (b) {
      b.onclick = function () { C.go("situation", { tab: b.dataset.tab }); };
    });
    if (tab === "quality") await renderDataQuality();
    else if (tab === "tasks") await renderDataTasks();
    else await renderDataResources();
  };

  function num0(v) { return v == null ? "—" : Number(v).toLocaleString("en-US"); }

  async function renderDataResources() {
    var box = document.getElementById("stBody");
    try {
      var res = await Promise.all([
        C.get("/api/e2/data/datasets"),
        C.get("/api/e2/risk/regions"),
        C.get("/api/e2/risk/objects?limit=200")
      ]);
      var ds = res[0].items || [];
      var regions = res[1].items || [], objects = res[2].items || [];
      var objectsTotal = res[2].total || objects.length;
      var bc = res[2].band_counts || {};
      var updated = res[2].updated_at || (res[1].batch || {}).finished_at;

      var h = panel(L("数据集", "Datasets"),
        C.table([L("数据集", "Dataset"), L("版本", "Version"), L("类型", "Mode"), L("图像数", "Images"),
          L("类别数", "Classes"), L("总行数", "Rows"), L("状态", "Status"), L("操作", "Action")],
          ds.map(function (x) {
            return {
              attr: ' data-pack="' + esc(x.pack_id) + '" style="cursor:pointer"',
              cells: [esc(x.name || x.pack_id), '<span class="mono">' + esc(x.version || "—") + "</span>",
                esc(x.mode || "—"), esc(x.image_count == null ? "—" : x.image_count),
                esc(x.class_count == null ? "—" : x.class_count), esc(x.total_rows == null ? "—" : x.total_rows),
                esc(x.status || "—"), '<button class="btn ghost" data-open="' + esc(x.pack_id) +
                '">' + esc(L("详情", "Detail")) + "</button>"]
            };
          })));

      h += panel(L("聚合产物", "Aggregates"),
        '<div class="stack">' +
        C.hbars([
          { label: L("高", "High"), value: bc.high || 0, text: String(bc.high == null ? "—" : bc.high), color: "#922f22" },
          { label: L("中", "Medium"), value: bc.medium || 0, text: String(bc.medium == null ? "—" : bc.medium), color: "#a1502c" },
          { label: L("低", "Low"), value: bc.low || 0, text: String(bc.low == null ? "—" : bc.low), color: "#78866c" }
        ]) + "</div>" +
        C.table([L("区域", "Region"), L("作物", "Crop"), L("病种", "Disease"), L("对象数", "Objects"),
          L("风险均值", "Mean risk"), L("告警数", "Alerts")],
          regions.map(function (r) {
            return { cells: [esc([r.region_id, r.region].filter(Boolean).join(" · ")), esc(cropLabel(r.crop)),
              '<span class="mono">' + esc(r.class) + "</span>", esc(r.object_count),
              esc(r.risk == null ? "—" : Number(r.risk).toFixed(4)), esc(r.alert_count)] };
          })),
        L("区域 " + regions.length + " / 对象 " + objectsTotal, regions.length + " regions / " + objectsTotal + " objects"));

      box.innerHTML = h;
      box.querySelectorAll("[data-open]").forEach(function (b) {
        b.onclick = function (e) { e.stopPropagation(); openDataset(b.getAttribute("data-open")); };
      });
      box.querySelectorAll("tr[data-pack]").forEach(function (tr) {
        tr.onclick = function () { openDataset(tr.getAttribute("data-pack")); };
      });
    } catch (e) { box.innerHTML = C.errorBox(e.message); }
  }

  async function openDataset(packId) {
    C.openDrawer(C.loading());
    var d;
    try { d = await C.get("/api/e2/data/datasets/" + encodeURIComponent(packId)); }
    catch (e) { C.openDrawer(C.errorBox(e.message)); return; }
    var p = d.item || {}, q = d.quality || {};
    var lic = q.license_table || [];
    var dist = q.class_dist || {};
    var keys = Object.keys(dist).sort(function (a, b) { return dist[b] - dist[a]; });
    var top = keys.slice(0, 12);
    var maxN = top.length ? Number(dist[top[0]]) : 0;
    var h = "<h3>" + esc(p.name || p.pack_id) + ' <span class="mono">' + esc(p.pack_version || "") + "</span></h3>" +
      kv(L("数据包", "Pack"), '<span class="mono">' + esc(p.pack_id) + "</span>") +
      kv(L("存储模式", "Storage"), esc(p.mode || "—")) +
      kv(L("来源", "Source"), esc(p.source || "—")) +
      kv(L("状态", "Status"), esc(p.status || "—")) +
      kv(L("图像数", "Images"), esc(p.image_count == null ? "—" : p.image_count)) +
      kv(L("总行数", "Total rows"), esc(q.total_rows == null ? "—" : q.total_rows)) +
      kv(L("纳入范围", "In scope"), esc(q.in_scope_rows == null ? "—" : q.in_scope_rows)) +
      kv(L("跨域测试行", "Cross-domain rows"), esc(q.cross_domain_rows == null ? "—" : q.cross_domain_rows)) +
      kv(L("类别数", "Classes"), esc(q.class_count_in_scope == null ? "—" : q.class_count_in_scope));

    h += '<div class="mt12"><b>' + esc(L("数据质量问题", "Quality flags")) + "</b>" +
      kv(L("精确重复已剔除", "Exact duplicates dropped"), esc(q.exact_duplicates_dropped == null ? "—" : q.exact_duplicates_dropped)) +
      kv(L("近似重复组", "Near-duplicate groups"), esc(q.near_dup_groups == null ? "—" : q.near_dup_groups)) +
      kv(L("最大重复组", "Largest group"), esc(q.largest_group == null ? "—" : q.largest_group)) +
      kv(L("坏图", "Bad images"), esc(q.bad_images_dropped == null ? "—" : q.bad_images_dropped)) +
      kv(L("跨类近似重复对", "Cross-class near-dup pairs"), esc(q.cross_class_near_dup_pairs == null ? "—" : q.cross_class_near_dup_pairs)) +
      kv(L("组跨切分", "Group cross split"), esc(q.group_cross_split == null ? "—" : q.group_cross_split)) + "</div>";

    if (top.length) {
      h += '<div class="mt12"><b>' + esc(L("类别分布（" + keys.length + " 类，前 12）", "Class distribution (" + keys.length + " classes, top 12)")) +
        "</b>" + C.hbars(top.map(function (k, i) {
          return { label: k, value: Number(dist[k]) / (maxN || 1) * 100,
                   text: String(dist[k]), color: ["#2f4a3a", "#4c6b52", "#78866c"][i % 3] };
        })) + "</div>";
    }

    var sd = q.split_dist || {};
    if (Object.keys(sd).length) {
      h += '<div class="mt12"><b>' + esc(L("切分规模", "Split sizes")) + "</b>" +
        kv("train", esc(sd.train == null ? "—" : sd.train)) +
        kv("val", esc(sd.val == null ? "—" : sd.val)) +
        kv("test", esc(sd.test == null ? "—" : sd.test)) + "</div>";
    }

    if (lic.length) {
      h += '<div class="mt12"><b>' + esc(L("来源与许可", "Sources and licences")) + "</b>" +
        C.table([L("来源", "Source"), L("国家", "Country"), L("许可", "Licence"),
          L("许可状态", "Status"), L("样本", "n")],
          lic.map(function (x) {
            return { cells: [esc(x.source), esc(x.country || "—"), esc(x.license || "—"),
              esc(x.license_status || "—"), esc(x.n == null ? "—" : x.n)] };
          })) + "</div>";
    }
    C.openDrawer(h);
  }

  async function renderDataQuality() {
    var box = document.getElementById("stBody");
    try {
      var res = await Promise.all([C.get("/api/e2/data/quality"), C.get("/api/e2/data/datasets")]);
      var q = res[0], ds = res[1].items || [];
      if (!q.ok) {
        box.innerHTML = C.emptyBox(L("还没有质量检查报告", "No quality report yet"),
          L("需要先运行数据流水线生成 dq_report.json。", "Run the data pipeline to produce dq_report.json."));
        return;
      }
      var s = q.summary || {};
      var passRate = (s.total ? (s.pass || 0) / s.total : null);
      var h = '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px">' +
        ringGauge(passRate, L("检查通过率", "Checks passed"),
          L((s.pass == null ? "—" : s.pass) + " / " + (s.total == null ? "—" : s.total) + " 项",
            (s.pass == null ? "—" : s.pass) + " / " + (s.total == null ? "—" : s.total) + " checks"),
          (s.fail ? "#a1502c" : "#2f4a3a"), { hideValue: true }) +
        '<div style="border:1px solid var(--line);padding:12px 14px;display:flex;flex-direction:column;justify-content:center">' +
        '<div style="font-size:13px;color:#5c6157">' + esc(L("失败项", "Failed checks")) + "</div>" +
        '<div style="font-size:24px;color:' + (s.fail ? "#922f22" : "#1b2a22") + '">' +
        (s.fail == null ? "—" : s.fail) + "</div>" +
        '<div class="ev-sub">' + esc(L("报告时间 ", "generated ") + timeStr(q.generated_at)) + "</div></div></div>";

      if (ds.length) {
        try {
          var det = await C.get("/api/e2/data/datasets/" + encodeURIComponent(ds[0].pack_id));
          var dist = (det.quality || {}).class_dist || {};
          var keys = Object.keys(dist).sort(function (a, b) { return dist[b] - dist[a]; });
          if (keys.length) {
            var maxN = Number(dist[keys[0]]) || 1;
            h += panel(L("类别分布（前 12）", "Class distribution (top 12)"),
              C.hbars(keys.slice(0, 12).map(function (k, i) {
                return { label: k, value: Number(dist[k]) / maxN * 100, text: String(dist[k]),
                         color: ["#2f4a3a", "#4c6b52", "#78866c"][i % 3] };
              })) + '<div class="ev-sub mt12">' + esc(L("共 " + keys.length + " 类；用于判断类别不均衡，不做重新配比。",
                keys.length + " classes; for imbalance assessment only, no rebalancing here.")) + "</div>");
          }
        } catch (e) { /* 分布缺失不阻断检查表 */ }
      }

      h += panel(L("检查项结果", "Checks"),
        C.table([L("编号", "ID"), L("检查项", "Check"), L("结果", "Result"), L("详情", "Detail")],
          (q.checks || []).map(function (x) {
            return { cells: ['<span class="mono">' + esc(x.id) + "</span>", esc(x.name),
              x.pass ? C.badge("soft", L("通过", "Passed")) : C.badge("urgent", L("失败", "Failed")),
              esc(x.detail == null ? "—" : x.detail)] };
          })),
        esc(L("来源 " + q.source + "；页面只读，不重算", "From " + q.source + "; read-only")));
      h += '<div class="ev-sub mt12">' + esc(L("质量检查由离线流水线执行并落盘；本页只展示结果，不发起检查。",
        "Quality checks run in the offline pipeline and are stored on disk; this page only shows results.")) + "</div>";
      box.innerHTML = h;
    } catch (e) { box.innerHTML = C.errorBox(e.message); }
  }

  async function renderDataTasks() {
    var box = document.getElementById("stBody");
    try {
      var d = await C.get("/api/e2/data/tasks");
      var items = d.items || [];
      if (!items.length) {
        box.innerHTML = C.emptyBox(L("还没有处理任务记录", "No processing runs"),
          L("运行数据流水线后，这里会显示真实运行记录。", "Run the pipeline to populate real run records."));
        return;
      }
      var h = panel(L("处理任务记录", "Processing runs"),
        C.table([L("作业", "Job"), L("产出", "Output"), L("行数", "Rows"), L("输入行", "In rows"),
          L("输出行", "Out rows"), L("耗时(s)", "Elapsed"), L("更新时间", "Updated"), L("状态", "Status")],
          items.map(function (x) {
            var m = x.meta || {};
            return { cells: ['<span class="mono">' + esc(x.job) + "</span>",
              esc(x.output || "—"), esc(x.rows == null ? "—" : x.rows),
              esc(m.input_rows == null ? "—" : m.input_rows),
              esc(m.output_rows == null ? "—" : m.output_rows),
              esc(x.elapsed_s == null ? "—" : Number(x.elapsed_s).toFixed(1)),
              esc(timeStr(x.updated_at)), esc(statusText(x.status))] };
          })),
        esc(L("来源 " + d.source, "From " + d.source)));
      h += '<div class="ev-sub mt12">' + esc(L(
        "本页只读运行记录：执行由 scripts/v9 的 Spark 流水线触发，状态取自任务落盘结果。",
        "Read-only run records: runs are started by the Spark pipeline under scripts/v9; status comes from the stored task output.")) + "</div>";
      box.innerHTML = h;
    } catch (e) { box.innerHTML = C.errorBox(e.message); }
  }

  /* ============================================================ 06 模型评估（Dashboard） */
  function shortCls(c, crop) {
    var s = String(c || "");
    return s.indexOf(crop + "_") === 0 ? s.slice(crop.length + 1) : s;
  }

  function ringGauge(v, label, def, color, opts) {
    opts = opts || {};
    var pct = (v == null || !isFinite(v)) ? 0 : Math.max(0, Math.min(1, Number(v)));
    var r = 30, c = 2 * Math.PI * r;
    return '<div style="border:1px solid var(--line);padding:12px 14px;display:flex;gap:12px;align-items:center;min-width:0">' +
      '<svg width="76" height="76" viewBox="0 0 76 76" style="flex:0 0 76px">' +
      '<circle cx="38" cy="38" r="' + r + '" fill="none" stroke="#e6e1d4" stroke-width="7"/>' +
      '<circle cx="38" cy="38" r="' + r + '" fill="none" stroke="' + color + '" stroke-width="7" ' +
      'stroke-linecap="round" stroke-dasharray="' + (pct * c).toFixed(1) + " " + c.toFixed(1) +
      '" transform="rotate(-90 38 38)"/>' +
      '<text x="38" y="43" text-anchor="middle" font-size="15" fill="#1b2a22">' +
      (v == null ? "—" : (pct * 100).toFixed(2)) + "</text></svg>" +
      '<div style="min-width:0"><div style="font-size:13px;color:#5c6157">' + esc(label) + "</div>" +
      (opts.hideValue ? "" : '<div style="font-size:16px;color:#1b2a22;margin-top:2px">' +
        (v == null ? "—" : Number(v).toFixed(4)) + "</div>") +
      (def ? '<div class="ev-sub" style="margin-top:2px">' + esc(def) + "</div>" : "") + "</div></div>";
  }

  function cmColor(v, diag, max) {
    if (!v) return "transparent";
    var t = Math.min(1, Math.sqrt(Number(v) / max));
    if (diag) return "rgba(47,74,58," + (0.10 + 0.62 * t).toFixed(3) + ")";
    return "rgba(146,47,34," + (0.08 + 0.72 * t).toFixed(3) + ")";
  }

  function matrix2x2(tp, fp, fn, tn) {
    var total = tp + fp + fn + tn || 1;
    var cells = [
      { k: "TN", v: tn, c: "#2f4a3a" }, { k: "FP", v: fp, c: "#922f22" },
      { k: "FN", v: fn, c: "#a1502c" }, { k: "TP", v: tp, c: "#456451" }
    ];
    return '<div style="display:grid;grid-template-columns:repeat(2,1fr);gap:6px">' +
      cells.map(function (x) {
        return '<div style="background:' + x.c + ';color:#f7f4ea;padding:10px 12px">' +
          '<div style="font-size:12px;opacity:.8">' + x.k + "</div>" +
          '<div style="font-size:20px">' + x.v + "</div>" +
          '<div style="font-size:11px;opacity:.8">' + (x.v / total * 100).toFixed(1) + "%</div></div>";
      }).join("") + "</div>";
  }

  PAGES.models = async function (main, params) {
    if (!needAdmin()) return;
    var tab = ["clf", "severity", "versions", "bundles", "pr"].indexOf(params.tab) >= 0 ? params.tab : "clf";
    var tabs = [["clf", L("分类表现", "Classification")], ["severity", L("严重度与外验", "Severity & external")],
                ["versions", L("评估记录", "Evaluation records")], ["bundles", L("模型包", "Bundles")],
                ["pr", L("风险 PR 曲线", "Risk PR curves")]];
    main.innerHTML = '<div class="tabs">' + tabs.map(function (x) {
      return '<button data-tab="' + x[0] + '" class="' + (x[0] === tab ? "on" : "") + '">' + esc(x[1]) + "</button>";
    }).join("") + '</div><div id="mdBody">' + C.loading() + '</div><div id="cmTip" style="position:fixed;' +
      'pointer-events:none;background:#1b2a22;color:#f4f0e4;padding:6px 9px;font-size:12px;display:none;z-index:99"></div>';
    main.querySelectorAll("[data-tab]").forEach(function (b) {
      b.onclick = function () { C.go("models", { tab: b.dataset.tab }); };
    });

    var box = document.getElementById("mdBody");
    try {
      var res = await Promise.all([C.get("/api/e2/models"), C.get("/api/e2/eval/severity"),
        C.get("/api/e2/eval/external"), C.get("/api/e2/eval/classification"),
        C.get("/api/e2/eval/versions")]);
      var models = res[0], sev = res[1].data || {}, ext = res[2] || {};
      var clf = res[3] || {}, vers = res[4] || {};
      if (tab === "pr") {
        var subs = [{ v: "observed", t: L("真实观测", "Observed") },
          { v: "constructed", t: L("构造事件", "Constructed") },
          { v: "all", t: L("合并", "All") }];
        box.innerHTML = '<div class="filter-row">' +
          field(L("口径", "Subset"), "mdPrSubset", subs, "observed") + "</div>" +
          '<div id="mdPrChart" style="height:360px"></div><div id="mdPrNote" class="ev-sub"></div>';
        document.getElementById("mdPrSubset").onchange = function () { loadPrCurve(); };
        await loadPrCurve();
      }
      else if (tab === "clf") box.innerHTML = modelClfHtml(clf);
      else if (tab === "severity") box.innerHTML = modelSeverityHtml(sev, ext);
      else if (tab === "versions") box.innerHTML = modelVersionsHtml(vers);
      else box.innerHTML = modelBundlesHtml(models);
      if (tab === "clf" && clf.ok) bindClfDashboard(clf, models);
      if (tab === "versions") bindVersionDashboard(vers);
    } catch (e) { box.innerHTML = C.errorBox(e.message); }
  };

  /* 风险 PR 曲线：直接画 /api/e2/eval/pr-curve 返回的测试集分数，不补点、不平滑。 */
  async function loadPrCurve() {
    var sel = document.getElementById("mdPrSubset");
    if (!sel) return;
    try {
      var d = await C.get("/api/e2/eval/pr-curve?subset=" + encodeURIComponent(sel.value));
      var th = C.chartTheme();
      var cols = { gbt: "#922f22", lstm: "#a1502c", tft: "#78866c", fuse: "#4a6b7c" };
      var names = { gbt: "GBT", lstm: "LSTM", tft: "TFT", fuse: L("晚期融合", "Fusion") };
      var series = Object.keys(d.curves).map(function (k) {
        var c = d.curves[k];
        return { name: names[k] + " (AUC " + c.pr_auc + ")", type: "line", showSymbol: false,
          data: c.recall.map(function (r, i) { return [r, c.precision[i]]; }),
          lineStyle: { color: cols[k], width: 2 }, itemStyle: { color: cols[k] } };
      });
      C.chart(document.getElementById("mdPrChart"), {
        grid: { left: 46, right: 16, top: 18, bottom: 40 },
        tooltip: { trigger: "axis" },
        legend: { top: 0, textStyle: { color: th.muted, fontSize: 11 } },
        xAxis: { type: "value", name: L("召回率", "Recall"), min: 0, max: 1,
          nameTextStyle: { color: th.muted }, axisLabel: { color: th.muted },
          splitLine: { lineStyle: { color: th.line } } },
        yAxis: { type: "value", name: L("精确率", "Precision"), min: 0, max: 1,
          nameTextStyle: { color: th.muted }, axisLabel: { color: th.muted },
          splitLine: { lineStyle: { color: th.line } } },
        series: series
      });
      var note = document.getElementById("mdPrNote");
      if (note) note.textContent = L("测试行 " + d.n + " · 正例率 " + d.pos_rate +
        " · 分数来自 models_v10/seq/test_scores.npz",
        "test rows " + d.n + " · positives " + d.pos_rate +
        " · scores from models_v10/seq/test_scores.npz");
    } catch (e) {
      var n = document.getElementById("mdPrNote");
      if (n) n.textContent = C.esc ? C.esc(e.message) : e.message;
    }
  }

  function modelClfHtml(clf) {
    if (!clf.ok) {
      return '<div class="ev-sub">' + esc(L("尚未生成分类评估产物：运行 scripts/v9/build_clf_eval.py 后刷新。",
        "Classification artifact missing: run scripts/v9/build_clf_eval.py and refresh.")) + "</div>";
    }
    var crops = Object.keys(clf.crops || {});
    var first = crops[0];
    var prod = '<div class="md-prod">' +
      '<div class="md-prod-card"><div class="md-prod-t">' + esc(L("图像识别（CNN）", "Image recognition (CNN)")) + "</div>" +
      '<div class="md-prod-n">53</div><div class="md-prod-s">' + esc(L("ResNet18 统一类目 + 分作物仲裁", "ResNet18 unified classes + per-crop arbitration")) + "</div>" +
      '<div class="md-prod-note">' + esc(L("留出集 855 张有效样本准确率 89.94%。", "89.94% on 855 valid holdout samples.")) + "</div></div>" +
      '<div class="md-prod-card"><div class="md-prod-t">' + esc(L("发病预测（机器学习）", "Disease forecast (ML)")) + "</div>" +
      '<div class="md-prod-n">GBT</div><div class="md-prod-s">' + esc(L("72 维特征，输出 30 天累计越线概率", "72 features, 30-day cumulative crossing probability")) + "</div>" +
      '<div class="md-prod-note">' + esc(L("构造事件表 30 天 PR-AUC 0.8767。", "30-day PR-AUC 0.8767 on the constructed event table.")) + "</div></div></div>";
    return prod + '<div class="filter-row">' +
      field(L("作物", "Crop"), "mdCrop", crops.map(function (c) { return { v: c, t: cropLabel(c) }; }), first) +
      "</div>" +
      '<div id="clfDash"></div>';
  }

  function clfDashboardHtml(clf, crop, selClass) {
    var c = (clf.crops || {})[crop];
    if (!c) return C.emptyBox(L("该作物没有评估产物", "No artifact for this crop"));
    var labels = c.labels || [];
    var cm = c.confusion || [];
    var pc = c.per_class || [];
    var total = c.n_test || 1;
    var macroP = pc.length ? pc.reduce(function (a, b) { return a + (b.precision || 0); }, 0) / pc.length : null;
    var macroR = pc.length ? pc.reduce(function (a, b) { return a + (b.recall || 0); }, 0) / pc.length : null;
    var max = 1;
    cm.forEach(function (row) { row.forEach(function (x) { if (Number(x) > max) max = Number(x); }); });
    var idxOf = function (name) { return labels.indexOf(name); };
    var sel = selClass || (pc.slice().sort(function (a, b) { return a.f1 - b.f1; })[0] || {}).class || labels[0];
    var si = idxOf(sel);

    var h = '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(206px,1fr));gap:10px">' +
      ringGauge(c.accuracy, "Accuracy", L("总体准确率", "overall accuracy"), "#2f4a3a") +
      ringGauge(c.macro_f1, "Macro-F1", L("部署模型逐类均值", "deployed model class mean"), "#456451") +
      ringGauge(macroP, "Macro-Precision", L("逐类精确率均值", "mean of per-class precision"), "#78866c") +
      ringGauge(macroR, "Macro-Recall", L("逐类召回率均值", "mean of per-class recall"), "#a1502c") +
      ringGauge(c.error_total / total, L("错误率", "Error rate"), L("错误样本 / 测试样本", "errors / test samples"), "#922f22", { hideValue: true }) +
      "</div>";

    /* 左：热力图；右：所选类别面板。行/列用编号，编号→类别名在图例里给全 */
    var pad2 = function (i) { return ("0" + (i + 1)).slice(-2); };
    var cols = "96px repeat(" + labels.length + ",minmax(0,1fr))";
    var head = '<div style="display:grid;grid-template-columns:' + cols +
      ';gap:1px;font-size:9px;color:#5c6157">' +
      "<div></div>" + labels.map(function (l, j) {
        return '<div style="text-align:center;padding:2px 0" title="' + esc(l) + '">' + pad2(j) + "</div>";
      }).join("") + "</div>";
    var body = cm.map(function (row, i) {
      var rowSum = row.reduce(function (a, b) { return a + Number(b || 0); }, 0) || 1;
      var colSums = labels.map(function (_l, j) {
        return cm.reduce(function (a, r) { return a + Number(r[j] || 0); }, 0) || 1;
      });
      return '<div style="display:grid;grid-template-columns:' + cols + ';gap:1px;align-items:stretch">' +
        '<div style="font-size:9px;color:#5c6157;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;' +
        'display:flex;align-items:center" title="' + esc(labels[i]) + '">' + pad2(i) + " " +
        esc(shortCls(labels[i], crop)) + "</div>" +
        row.map(function (x, j) {
          var v = Number(x) || 0;
          var diag = i === j;
          var dark = v / max > 0.45;
          return '<div data-cm="' + i + "-" + j + '" data-v="' + v + '" data-t="' + esc(labels[i]) +
            '" data-p="' + esc(labels[j]) + '"' + (v && !diag ? ' data-click="1"' : "") +
            ' data-rowpct="' + (v / rowSum * 100).toFixed(1) +
            '" data-colpct="' + (v / colSums[j] * 100).toFixed(1) + '" ' +
            'style="aspect-ratio:1;display:flex;align-items:center;justify-content:center;font-size:10px;' +
            "background:" + cmColor(v, diag, max) + ";color:" + (dark ? "#f7f4ea" : "#1b2a22") + ";" +
            (v && !diag ? "cursor:pointer;" : "") + '">' + (v || "") + "</div>";
        }).join("") + "</div>";
    }).join("");
    var legend = '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));' +
      'gap:0 12px;font-size:10px;color:#5c6157;margin-top:8px">' +
      labels.map(function (l, i) {
        return "<div><b>" + pad2(i) + "</b> " + esc(shortCls(l, crop)) + "</div>";
      }).join("") + "</div>";

    var rowSel = pc.filter(function (x) { return x.class === sel; })[0] || {};
    var tp = (cm[si] || [])[si] || 0;
    var fn = ((cm[si] || []).reduce(function (a, b) { return a + Number(b || 0); }, 0)) - tp;
    var fp = cm.reduce(function (a, r) { return a + Number((r || [])[si] || 0); }, 0) - tp;
    var tn = total - tp - fp - fn;
    var avg = function (k) {
      return pc.length ? pc.reduce(function (a, b) { return a + (b[k] || 0); }, 0) / pc.length : 0;
    };
    var delta = function (k) {
      var d = (rowSel[k] || 0) - avg(k);
      return '<span style="color:' + (d >= 0 ? "#456451" : "#922f22") + '">' + (d >= 0 ? "+" : "") + d.toFixed(3) + "</span>";
    };

    h += '<div style="display:grid;grid-template-columns:minmax(0,1.55fr) minmax(260px,1fr);gap:12px;margin-top:12px">' +
      panel(L("混淆矩阵（行=真值，列=预测）", "Confusion matrix (rows truth, cols predicted)"),
        '<div style="overflow-x:auto"><div style="min-width:' + Math.max(360, labels.length * 22 + 96) + 'px">' +
        head + '<div style="display:grid;gap:1px">' + body + "</div></div></div>" + legend) +
      panel(L("类别诊断", "Class diagnostics"),
        field(L("类别", "Class"), "mdClass", pc.slice().sort(function (a, b) { return a.f1 - b.f1; })
          .map(function (x) { return { v: x.class, t: shortCls(x.class, crop) + "  F1 " + fmt(x.f1, 3) }; }), sel) +
        '<div class="mt12">' + C.table([L("指标", "Metric"), L("该类别", "Selected"), L("逐类均值", "Per-class mean")], [
          { cells: ["F1", esc(fmt(rowSel.f1, 4)) + " " + delta("f1"), esc(fmt(avg("f1"), 4))] },
          { cells: ["Recall", esc(fmt(rowSel.recall, 4)) + " " + delta("recall"), esc(fmt(avg("recall"), 4))] },
          { cells: ["Precision", esc(fmt(rowSel.precision, 4)) + " " + delta("precision"), esc(fmt(avg("precision"), 4))] },
          { cells: [L("样本数", "Support"), esc(rowSel.n == null ? "—" : rowSel.n), esc(total)] }
        ]) + "</div>" +
        '<div class="mt12"><b>' + esc(L("该类别 2×2", "Selected class 2x2")) + "</b>" +
        matrix2x2(tp, fp, fn, tn) + "</div>" +
        '<div class="actions mt12"><button class="btn primary" id="mdErr">' +
        esc(L("查看该类别错误样本", "Misclassified samples")) + "</button></div>") + "</div>";

    /* 分布与逐类 F1 */
    h += '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px;margin-top:12px">' +
      panel(L("类别分布（test）", "Class distribution (test)"),
        C.hbars(pc.slice().sort(function (a, b) { return b.n - a.n; }).map(function (x) {
          return { label: shortCls(x.class, crop), value: x.n, text: String(x.n), color: "#78866c" };
        }))) +
      panel(L("逐类错误率 1−F1（降序，问题类在顶部）", "Per-class error 1-F1 (descending)"),
        C.hbars(pc.slice().sort(function (a, b) { return a.f1 - b.f1; }).map(function (x) {
          return { label: shortCls(x.class, crop), value: Math.max(1, (1 - x.f1) * 100),
                   text: "F1 " + x.f1.toFixed(3),
                   color: x.f1 < 0.6 ? "#922f22" : (x.f1 < 0.8 ? "#a1502c" : "#456451") };
        }))) + "</div>";

    return h;
  }

  function bindClfDashboard(clf, models) {
    var wrap = document.getElementById("clfDash");
    var sel = document.getElementById("mdCrop");
    var tip = document.getElementById("cmTip");
    if (!wrap || !sel) return;
    var state = { crop: sel.value, cls: null };

    function bindTip() {
      wrap.querySelectorAll("[data-cm]").forEach(function (cell) {
        cell.onmousemove = function (e) {
          var v = Number(cell.getAttribute("data-v")) || 0;
          if (!v || cell.getAttribute("data-cm").split("-")[0] === cell.getAttribute("data-cm").split("-")[1]) {
            tip.style.display = "none"; return;
          }
          tip.innerHTML = esc(cell.getAttribute("data-t")) + " → " + esc(cell.getAttribute("data-p")) +
            "<br>" + L("数量", "Count") + " " + v + " · " + L("真值行占比", "row share") + " " +
            cell.getAttribute("data-rowpct") + "% · " + L("预测列占比", "column share") + " " +
            cell.getAttribute("data-colpct") + "%";
          tip.style.display = "block";
          tip.style.left = (e.clientX + 14) + "px";
          tip.style.top = (e.clientY + 12) + "px";
        };
        cell.onmouseleave = function () { tip.style.display = "none"; };
        cell.onclick = function () {
          var ij = cell.getAttribute("data-cm").split("-");
          if (ij[0] === ij[1] || !(Number(cell.getAttribute("data-v")))) return;
          var c = clf.crops[state.crop];
          openClfErrors(state.crop, c.labels[Number(ij[0])], c.labels[Number(ij[1])]);
        };
      });
      var cs = document.getElementById("mdClass");
      if (cs) cs.onchange = function () { state.cls = cs.value; draw(); };
      var eb = document.getElementById("mdErr");
      if (eb) eb.onclick = function () {
        var c = clf.crops[state.crop];
        var row = (c.per_class || []).filter(function (x) { return x.class === state.cls; })[0];
        if (row) openClfErrors(state.crop, row.class, null);
      };
    }
    function draw() {
      wrap.innerHTML = clfDashboardHtml(clf, state.crop, state.cls);
      bindTip();
    }
    sel.onchange = function () { state.crop = sel.value; state.cls = null; draw(); };
    draw();
  }

  async function openClfErrors(crop, trueCls, predCls) {
    C.openModal("<h3>" + esc(L("错误样本", "Misclassified samples")) + "</h3>" +
      '<div class="ev-sub">' + esc(L("真值 ", "truth ") + shortCls(trueCls, crop) +
        (predCls ? " → " + L("预测 ", "predicted ") + shortCls(predCls, crop)
          : L("（全部误判）", " (all misclassified)"))) +
      "</div>" + '<div id="errWrap" class="mt12">' + C.loading() + "</div>", function (m) {
        m.classList.add("wide");
      });
    var d;
    try {
      d = await C.get("/api/e2/eval/errors?" + qs({ crop: crop, true: trueCls, pred: predCls, limit: 24 }));
    } catch (e) {
      document.getElementById("errWrap").innerHTML = C.errorBox(e.message);
      return;
    }
    var box = document.getElementById("errWrap");
    if (!box) return;
    if (!d.items.length) {
      box.innerHTML = '<div class="ev-sub">' + esc(L("该格没有保存可显示的样本。", "No displayable samples stored.")) + "</div>";
      return;
    }
    box.innerHTML = '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(132px,1fr));gap:10px">' +
      d.items.map(function (e) {
        return '<figure style="margin:0"><img src="/api/e2/eval/sample?image_id=' +
          encodeURIComponent(e.image_id) + '" alt="" loading="lazy" ' +
          'style="width:100%;height:110px;object-fit:cover;border:1px solid var(--line)">' +
          '<figcaption class="ev-sub" style="margin-top:4px">' + esc(fmt(e.confidence, 3)) + " · " +
          esc(e.source || "—") + "</figcaption></figure>";
      }).join("") + "</div>" +
      '<div class="ev-sub mt12">' + esc(L("共 " + d.total + " 个可显示样本，显示前 " + d.items.length + " 个（按置信度降序）。",
        d.total + " displayable samples; showing top " + d.items.length + " by confidence.")) + "</div>";
  }

  function modelSeverityHtml(sev, ext) {
    var rh = (sev.rice_head || {});
    var cov = sev.coverage || {};
    var tm = sev.test_metrics || {};
    var totalRows = cov.total_rows || 0;
    var covered = cov.assessed_total || 0;
    var coverPct = totalRows ? (covered / totalRows) : null;
    var h = '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(206px,1fr));gap:10px">' +
      ringGauge(tm.test_acc, L("严重度准确率", "Severity accuracy"), L("test n=" + (tm.n_test == null ? "—" : tm.n_test),
        "test n=" + (tm.n_test == null ? "—" : tm.n_test)), "#2f4a3a") +
      ringGauge(rh.macro_f1, "Macro-F1", L("val+test n=" + (rh.n || "—") + "（切分已漂移）", "val+test; split drifted"), "#456451") +
      ringGauge(coverPct, L("真值覆盖", "Label coverage"),
        covered + " / " + (totalRows || "—"), "#a1502c") + "</div>";

    h += '<div style="display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px;margin-top:12px">' +
      panel(L("严重度混淆矩阵（0/1/3）", "Severity confusion (0/1/3)"),
        ((rh.confusion || []).length ? (function () {
          var labels = ["0", "1", "3"];
          var cm = rh.confusion;
          var max = 1;
          cm.forEach(function (r) { r.forEach(function (x) { if (Number(x) > max) max = Number(x); }); });
          return '<div style="display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:1px">' +
            '<div></div>' + labels.map(function (l) { return '<div class="ev-sub" style="text-align:center">预测 ' + l + "</div>"; }).join("") +
            cm.map(function (row, i) {
              return '<div class="ev-sub" style="display:flex;align-items:center">真值 ' + labels[i] + "</div>" +
                row.map(function (x, j) {
                  var v = Number(x) || 0;
                  return '<div style="aspect-ratio:1.5;display:flex;align-items:center;justify-content:center;' +
                    "background:" + cmColor(v, i === j, max) + ";color:" + (v / max > 0.45 ? "#f7f4ea" : "#1b2a22") +
                    '">' + v + "</div>";
                }).join("");
            }).join("") + "</div>";
        })() : '<div class="ev-sub">' + esc(L("没有混淆矩阵", "No confusion matrix")) + "</div>")) +
      panel(L("分病种严重度", "Per-disease severity"),
        (rh.per_disease && Object.keys(rh.per_disease).length
          ? C.hbars(Object.keys(rh.per_disease).map(function (k) {
            var x = rh.per_disease[k] || {};
            return { label: k, value: Math.max(2, (x.macro_f1 || 0) * 100), text: fmt(x.macro_f1, 3),
                     color: (x.macro_f1 || 0) < 0.6 ? "#922f22" : "#456451" };
          })) : '<div class="ev-sub">—</div>')) + "</div>";

    var ev = ext.external_validation || {};
    var fe = ext.feasibility || {};
    var feNames = Object.keys(fe);
    var cases = 0, meets = 0;
    feNames.forEach(function (k) {
      var cs = (fe[k] || {}).cases || {};
      cases += Object.keys(cs).length;
      Object.keys(cs).forEach(function (c) { if (cs[c].meets) meets++; });
    });
    var alarmRatio = (ev.predict_all_events_rate != null && ev.event_rate)
      ? (ev.predict_all_events_rate / ev.event_rate).toFixed(1) : null;

    h += '<div style="margin-top:12px">' + panel(L("外部验证", "External validation"),
      '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px">' +
      ringGauge(ev.auroc_weather_model, L("AUROC（模型）", "AUROC (model)"),
        L("基线 " + fmt(ev.auroc_persistence, 4), "baseline " + fmt(ev.auroc_persistence, 4)), "#a1502c") +
      ringGauge(ev.event_rate, L("实际事件率", "Observed event rate"),
        L("预测越线 " + fmt(ev.predict_all_events_rate == null ? null : ev.predict_all_events_rate, 4),
          "predicted " + fmt(ev.predict_all_events_rate == null ? null : ev.predict_all_events_rate, 4)), "#78866c") +
      "</div>" +
      '<div class="mt12">' +
      kv(L("样本与单位", "Sample and unit"), esc(L(ev.n_rows + " 条对象-窗口 / " + (ev.n_objects || "—") + " 对象；单站 coffee_co_caldas",
        ev.n_rows + " object-window cases / " + (ev.n_objects || "—") + " objects; single site"))) +
      kv(L("提前量", "Lead time"), esc(L("预测中位 " + fmt(ev.median_predicted_lead_days, 0) + " 天 vs 观测 " +
        fmt(ev.median_actual_lead_days, 0) + " 天；误差中位 " + fmt(ev.median_abs_error_days, 0) + " 天",
        "median predicted " + fmt(ev.median_predicted_lead_days, 0) + " d vs observed " +
        fmt(ev.median_actual_lead_days, 0) + " d; median abs error " + fmt(ev.median_abs_error_days, 0) + " d"))) +
      kv(L("报警倾向", "Alarm tendency"), esc(alarmRatio ? L("约 " + alarmRatio + " 倍过度报警", "~" + alarmRatio + "x over-alarm") : "—")) +
      kv(L("可行性", "Feasibility"), esc(L(feNames.length + " 数据集 / " + cases + " 配置 / " + meets + " 达标",
        feNames.length + " datasets / " + cases + " configs / " + meets + " meeting the bar"))) + "</div>") + "</div>";
    return h;
  }

  function modelVersionsHtml(vers) {
    var vlist = vers.items || [];
    if (!vlist.length) return C.emptyBox(L("没有评估记录", "No evaluation records"));
    return panel(L("评估记录（模型版本）", "Evaluation records"),
      C.table([L("模型目录", "Dir"), L("作物", "Crop"), L("架构", "Arch"), L("测试样本", "n_test"),
        L("Accuracy", "Accuracy"), L("macro-F1", "macro-F1"), L("口径", "Definition"), L("状态", "Status")],
        vlist.map(function (v) {
          return { cells: ['<span class="mono">' + esc(v.dir) + "</span>", esc(cropLabel(v.crop)),
            esc(v.arch || "—"), esc(v.n_test == null ? "—" : v.n_test),
            esc(fmt(v.accuracy, 4)), esc(fmt(v.macro_f1, 4)), esc(v.metric_definition || "—"),
            v.deployed ? C.badge("soft", L("在用", "Deployed")) : C.badge("none", L("历史", "Historical"))] };
        }))) +
      '<div class="mt12">' + panel(L("版本对比", "Version comparison"),
        '<div class="filter-row">' + field(L("版本 A", "Version A"), "vA",
          vlist.map(function (v) { return { v: v.dir, t: v.dir }; }), vlist[0].dir) +
        field(L("版本 B", "Version B"), "vB",
          vlist.map(function (v) { return { v: v.dir, t: v.dir }; }), vlist.length > 1 ? vlist[1].dir : vlist[0].dir) +
        '<button class="btn primary" id="vCmp">' + esc(L("对比", "Compare")) + "</button></div>" +
        '<div id="cmpOut" class="mt12"></div>') + "</div>";
  }

  function bindVersionDashboard(vers) {
    var vlist = vers.items || [];
    var btn = document.getElementById("vCmp");
    if (!btn) return;
    btn.onclick = function () {
      var a = vlist.filter(function (v) { return v.dir === document.getElementById("vA").value; })[0];
      var b = vlist.filter(function (v) { return v.dir === document.getElementById("vB").value; })[0];
      var out = document.getElementById("cmpOut");
      if (!a || !b) { out.innerHTML = ""; return; }
      var sameCrop = a.crop === b.crop;
      var sameDef = String(a.metric_definition) === String(b.metric_definition);
      var classesA = (a.per_class || []).map(function (x) { return x.class; }).sort().join(",");
      var classesB = (b.per_class || []).map(function (x) { return x.class; }).sort().join(",");
      var sameClasses = classesA && classesA === classesB;
      var rows = [["Accuracy", a.accuracy, b.accuracy], ["macro-F1", a.macro_f1, b.macro_f1],
        [L("测试样本", "n_test"), a.n_test, b.n_test]];
      var h = '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(206px,1fr));gap:10px;margin-bottom:12px">' +
        ringGauge(a.accuracy, L("A 准确率", "A accuracy"), a.dir, "#78866c") +
        ringGauge(b.accuracy, L("B 准确率", "B accuracy"), b.dir, "#2f4a3a") +
        ringGauge(b.accuracy == null || a.accuracy == null ? null : Math.max(0, b.accuracy - a.accuracy),
          L("准确率提升", "Accuracy gain"), L("B − A", "B − A"), "#456451") + "</div>" +
        C.table([L("指标", "Metric"), a.dir, b.dir, L("差值", "Δ")],
          rows.map(function (r) {
            var d = (typeof r[1] === "number" && typeof r[2] === "number") ? (r[2] - r[1]) : null;
            return { cells: [esc(r[0]),
              esc(typeof r[1] === "number" ? r[1].toFixed(4) : (r[1] == null ? "—" : r[1])),
              esc(typeof r[2] === "number" ? r[2].toFixed(4) : (r[2] == null ? "—" : r[2])),
              esc(d == null ? "—" : (d >= 0 ? "+" : "") + d.toFixed(4))] };
          }));

      if (sameCrop && sameClasses && sameDef) {
        var mapA = {}, mapB = {};
        (a.per_class || []).forEach(function (x) { mapA[x.class] = x.f1; });
        (b.per_class || []).forEach(function (x) { mapB[x.class] = x.f1; });
        var diffs = Object.keys(mapA).filter(function (k) { return mapB[k] != null; })
          .map(function (k) { return { k: k, d: mapB[k] - mapA[k] }; })
          .sort(function (p, q) { return p.d - q.d; });
        h += '<div class="mt12"><b>' + esc(L("逐类 F1 变化（B − A，红=退步）", "Per-class F1 change (B − A)")) + "</b>" +
          C.hbars(diffs.map(function (x) {
            var w = Math.min(100, Math.abs(x.d) * 100 + 2);
            return { label: shortCls(x.k, a.crop), value: w,
                     text: (x.d >= 0 ? "+" : "") + x.d.toFixed(3),
                     color: x.d < 0 ? "#922f22" : "#456781" };
          })) + "</div>";
      } else {
        h += '<div class="ev-sub mt12">' + esc(L("两版本类别集合、分类体系或口径不同，逐类对比不成立，仅提供整体指标。",
          "Class sets, taxonomy or definitions differ, so per-class comparison is not valid; only overall metrics are shown.")) + "</div>";
      }
      out.innerHTML = h;
    };
  }

  function modelBundlesHtml(models) {
    var ms = models.metrics_summary || [];
    return panel(L("模型包", "Model bundles"),
      C.table([L("版本", "Version"), L("作物", "Crop"), L("架构", "Architecture"), L("状态", "Status"), L("启用时间", "Activated")],
        (models.items || []).map(function (m) {
          return { cells: ['<span class="mono">' + esc(m.version) + "</span>", esc(cropScope(m.crop)),
            esc(m.architecture || "—"),
            esc(m.status === "active" ? L("在用", "Active") : L("历史", "Retired")),
            esc(timeStr(m.activated_at))] };
        }))) +
      '<div class="mt12">' + panel(L("分作物部署指标（test）", "Per-crop deployed metrics (test)"),
        C.table([L("作物", "Crop"), L("类别数", "Classes"), L("macro-F1", "macro-F1"), L("准确率", "Accuracy"), L("测试样本", "Test n")],
          ms.map(function (m) {
            return { cells: [esc(cropLabel(m.crop)), esc(m.n_classes), esc(fmt(m.macro_f1, 4)),
              esc(fmt(m.acc, 4)), esc(m.n_test)] };
          })), esc(L("取各模型 metrics.json 的部署指标", "From each metrics.json"))) + "</div>";
  }

  /* ============================================================ 07 系统管理 */
  PAGES.admin = async function (main, params) {
    if (!needAdmin()) return;
    var tab = ["users", "datasets", "audit", "service", "usage"].indexOf(params.tab) >= 0 ? params.tab : "users";
    var tabs = [["users", L("账号", "Accounts")], ["datasets", L("数据集", "Datasets")],
                ["audit", L("操作审计", "Audit")], ["service", L("服务", "Service")],
                ["usage", L("用量", "Usage")]];
    main.innerHTML = '<div class="tabs">' + tabs.map(function (x) {
        return '<button data-tab="' + x[0] + '" class="' + (x[0] === tab ? "on" : "") + '">' + esc(x[1]) + "</button>";
      }).join("") + '</div><div id="adBody">' + C.loading() + "</div>";
    main.querySelectorAll("[data-tab]").forEach(function (b) {
      b.onclick = function () { C.go("admin", { tab: b.dataset.tab }); };
    });
    if (tab === "users") await adminUsers();
    else if (tab === "datasets") await adminDatasets();
    else if (tab === "audit") await adminAudit();
    else if (tab === "service") await adminService();
    else await adminUsage();
  };

  async function adminUsers() {
    var box = document.getElementById("adBody");
    try {
      var d = await C.get("/api/e2/admin/users");
      var roleOpts = [{ v: "user", t: L("普通用户", "User") }, { v: "admin", t: L("管理员", "Admin") }];
      box.innerHTML = panel(L("账号", "Accounts"),
        C.table([L("ID", "ID"), L("用户名", "Username"), L("显示名", "Display name"), L("角色", "Role"),
          L("状态", "Status"), L("最近登录", "Last login"), L("操作", "Actions")],
          d.items.map(function (u) {
            return {
              attr: ' data-uid="' + esc(u.id) + '"',
              cells: [esc(u.id), esc(u.username), esc(u.display_name || "—"),
                '<select class="select" data-role="' + esc(u.id) + '">' + opt(roleOpts, u.role) + "</select>",
                esc(u.status === "active" ? L("启用", "Active") : L("停用", "Disabled")), esc(timeStr(u.last_login)),
                '<button class="btn ghost" data-del="' + esc(u.id) + '" data-name="' + esc(u.username) + '">' +
                esc(L("删除", "Delete")) + "</button>"]
            };
          })) +
        '<div class="mt12"><b>' + esc(L("新建账号", "New account")) + "</b><div class=\"upload-row\">" +
        inp(L("用户名", "Username"), "nuName", "text", "", "") +
        inp(L("密码（至少 6 位）", "Password (6+)"), "nuPass", "password", "", "") +
        inp(L("显示名", "Display name"), "nuDisp", "text", "", "") +
        field(L("角色", "Role"), "nuRole", roleOpts, "user") +
        '<button class="btn primary" id="nuBtn">' + esc(L("创建", "Create")) + "</button></div></div>");

      box.querySelectorAll("[data-role]").forEach(function (sel) {
        sel.onchange = async function () {
          try {
            await C.api("/api/e2/admin/users/" + sel.getAttribute("data-role"),
              { method: "PATCH", body: JSON.stringify({ role: sel.value }) });
            C.toast(L("已更新角色", "Role updated"));
          } catch (e) { C.toast(e.message, true); }
        };
      });
      box.querySelectorAll("[data-del]").forEach(function (b) {
        b.onclick = function () {
          C.confirmDialog(L("删除账号", "Delete account"),
            L("确认删除 " + b.getAttribute("data-name") + "？该操作不可撤销。",
              "Delete " + b.getAttribute("data-name") + "? This cannot be undone."),
            async function () {
              await C.api("/api/e2/admin/users/" + b.getAttribute("data-del"), { method: "DELETE" });
              C.toast(L("已删除", "Deleted"));
              adminUsers();
            }, L("删除", "Delete"));
        };
      });
      document.getElementById("nuBtn").onclick = async function () {
        try {
          await C.post("/api/e2/admin/users", {
            username: document.getElementById("nuName").value.trim(),
            password: document.getElementById("nuPass").value,
            display_name: document.getElementById("nuDisp").value.trim(),
            role: document.getElementById("nuRole").value
          });
          C.toast(L("已创建", "Created"));
          adminUsers();
        } catch (e) { C.toast(e.message, true); }
      };
      box.insertAdjacentHTML("beforeend", rolePanel());
    } catch (e) { box.innerHTML = C.errorBox(e.message); }
  }

  /* 角色说明：内容与代码里真实生效的控制一致（导航 data-roles + 接口 require_admin） */
  function rolePanel() {
    return panel(L("角色与访问控制", "Roles and access control"),
      C.table([L("角色", "Role"), L("可见模块", "Visible modules"),
        L("数据范围", "Data scope"), L("可执行操作", "Allowed actions")], [
        { cells: ["<b>admin</b>", esc(L("六个模块全部", "All six modules")),
          esc(L("全量（匿名历史记录除外）", "All records (anonymous history excluded)")),
          esc(L("账号管理、知识维护、数据与评估查看、识别与建议",
            "Accounts, knowledge editing, data and evaluation views, diagnosis and advice"))] },
        { cells: ["<b>user</b>", esc(L("识别预警 / 识别记录", "Diagnosis / Records")),
          esc(L("仅本人记录", "Own records only")),
          esc(L("上传识别、生成建议、查看自己的记录", "Diagnose, generate advice, view own records"))] }
      ]));
  }

  async function adminAudit() {
    var box = document.getElementById("adBody");
    var f = S.auditFilters || (S.auditFilters = { action: "", entity_type: "", date_from: "", date_to: "" });
    box.innerHTML = '<div class="filter-row">' +
      '<label class="field"><span>' + esc(L("动作", "Action")) +
      '</span><input class="inp" id="auAction" value="' + esc(f.action) + '" placeholder="create / update / delete"></label>' +
      '<label class="field"><span>' + esc(L("对象类型", "Entity")) +
      '</span><input class="inp" id="auEntity" value="' + esc(f.entity_type) + '" placeholder="app_user / kb_entry"></label>' +
      '<label class="field"><span>' + esc(L("开始日期", "From")) +
      '</span><input class="inp" id="auFrom" type="date" value="' + esc(f.date_from) + '"></label>' +
      '<label class="field"><span>' + esc(L("结束日期", "To")) +
      '</span><input class="inp" id="auTo" type="date" value="' + esc(f.date_to) + '"></label>' +
      '<button class="btn primary" id="auGo">' + esc(L("查询", "Search")) + '</button>' +
      '<button class="btn" id="auClear">' + esc(L("清空", "Clear")) + "</button></div>" +
      '<div id="auBody">' + C.loading() + "</div>";
    document.getElementById("auGo").onclick = function () {
      S.auditFilters = {
        action: document.getElementById("auAction").value.trim(),
        entity_type: document.getElementById("auEntity").value.trim(),
        date_from: document.getElementById("auFrom").value,
        date_to: document.getElementById("auTo").value
      };
      loadAudit();
    };
    document.getElementById("auClear").onclick = function () {
      S.auditFilters = null; adminAudit();
    };
    loadAudit();
  }

  async function loadAudit() {
    var box = document.getElementById("auBody");
    if (!box) return;
    var f = S.auditFilters || {};
    box.innerHTML = C.loading();
    try {
      var d = await C.get("/api/e2/audit/logs?" + qs({
        limit: 200, action: f.action, entity_type: f.entity_type,
        date_from: f.date_from, date_to: f.date_to
      }));
      if (!d.items.length) {
        box.innerHTML = C.emptyBox(L("没有匹配的审计记录", "No matching audit records"));
        return;
      }
      box.innerHTML = C.table(
        [L("时间", "Time"), L("操作人", "Operator"), L("动作", "Action"), L("对象", "Entity"),
         L("对象编号", "Entity id"), L("摘要", "Payload")],
        d.items.map(function (x) {
          var who = x.username ? (x.display_name || x.username) : L("—（历史记录未记录操作人）", "— (operator not recorded)");
          var p = x.payload || {};
          var keys = Object.keys(p);
          return { cells: [esc(timeStr(x.created_at)), esc(who),
            '<span class="mono">' + esc(x.action) + "</span>",
            '<span class="mono">' + esc(x.entity_type) + "</span>",
            '<span class="mono">' + esc(x.entity_id) + "</span>",
            esc(keys.length ? keys.map(function (k) {
              return k + "=" + (Array.isArray(p[k]) ? p[k].join("/") : String(p[k]));
            }).join("；") : "—")] };
        }));
    } catch (e) { box.innerHTML = C.errorBox(e.message); }
  }

  async function adminDatasets() {
    var box = document.getElementById("adBody");
    try {
      var res = await Promise.all([C.get("/api/e2/packs"), C.get("/api/e2/stats")]);
      var packs = res[0].items || [], stats = res[1];
      box.innerHTML = panel(L("数据集", "Datasets"),
        C.table([L("数据包", "Pack"), L("名称", "Name"), L("版本", "Version"), L("状态", "Status"),
          L("图像数", "Images"), L("类别数", "Classes"), L("创建时间", "Created")],
          packs.map(function (p) {
            var n = packClasses(p);
            return { cells: [esc(p.pack_id), esc(p.name || "—"), esc(p.pack_version || "—"),
              esc(p.status || "—"), esc(p.image_count), esc(n == null ? "—" : n), esc(timeStr(p.created_at))] };
          })));
    } catch (e) { box.innerHTML = C.errorBox(e.message); }
  }

  async function adminService() {
    var box = document.getElementById("adBody");
    try {
      var res = await Promise.all([C.get("/api/e2/health"), C.get("/api/e2/spark")]);
      var h = res[0], sp = res[1], fc = h.forecast || {}, sk = h.spark || {};
      var up = h.uptime_s == null ? "—" : (h.uptime_s >= 3600
        ? Math.floor(h.uptime_s / 3600) + " 小时 " + Math.floor((h.uptime_s % 3600) / 60) + " 分"
        : Math.floor(h.uptime_s / 60) + " 分 " + (h.uptime_s % 60) + " 秒");
      box.innerHTML = panel(L("服务", "Service"),
        '<div class="summary-grid">' +
        C.metric(L("服务状态", "Service"), h.ok ? C.badge("soft", L("运行中", "Running")) : C.badge("urgent", L("异常", "Down"))) +
        C.metric(L("进程", "Process"), "PID " + esc(h.pid == null ? "—" : h.pid)) +
        C.metric(L("已运行", "Uptime"), esc(up)) +
        C.metric(L("推理轴", "Decision axis"), esc(h.axis_version || "—")) +
        "</div>" +
        '<div class="stack">' +
        kv(L("识别模型", "Recognition"), h.model_exported
          ? C.badge("soft", L("53 类统一模型 + 分作物仲裁", "53-class unified + per-crop arbitration"))
          : C.badge("urgent", L("权重缺失", "Weights missing"))) +
        kv(L("预测模型", "Forecast"), (fc.ok ? C.badge("soft", L("可用", "Ready")) : C.badge("warning", L("不可用", "Unavailable"))) +
          " " + esc([fc.mode, fc.model, fc.features ? fc.features + " 维特征" : ""].filter(Boolean).join(" · "))) +
        kv(L("Spark 本地虚拟集群", "Spark local cluster"),
          (sk.java ? C.badge("soft", L("运行时就绪", "Runtime ready")) : C.badge("warning", L("未检测到 Java", "Java missing"))) +
          " " + esc((sk.master || "local[4]") + " · " + L("按需批处理，常驻服务只读快照", "on-demand batch; API reads snapshots"))) +
        kv(L("数据库", "Database"), h.db ? C.badge("soft", L("可访问", "Reachable")) : C.badge("urgent", L("不可用", "Unavailable"))) +
        kv(L("Spark 作业记录", "Spark jobs"), esc(L((sp.items || []).length + " 个", (sp.items || []).length + " jobs"))) +
        "</div>" +
        '<div class="wx-life mt12"><button class="btn ghost" id="adDiagBtn">' +
        esc(L("复制诊断信息", "Copy diagnostics")) + "</button>" +
        '<button class="btn ghost" id="adStopBtn" style="margin-left:8px;color:#a3352b;border-color:#d9b3ae">' +
        esc(L("关闭服务", "Stop service")) + "</button></div>",
        esc(L("停止后页面将断开；双击桌面“CropGuard 一键启动”可重新拉起全部服务。",
          "Stopping disconnects the page; use the desktop launcher to start again.")));
      var diag = document.getElementById("adDiagBtn");
      if (diag) diag.onclick = function () {
        var txt = JSON.stringify({ health: h, spark_jobs: (sp.items || []).length }, null, 2);
        if (navigator.clipboard) navigator.clipboard.writeText(txt);
        C.toast(L("诊断信息已复制", "Diagnostics copied"));
      };
      var stop = document.getElementById("adStopBtn");
      if (stop) stop.onclick = function () {
        C.confirmDialog(L("关闭服务", "Stop service"),
          L("确认关闭 CropGuard 服务？当前页面会断开，未保存的操作会丢失。",
            "Stop the CropGuard service? This page will disconnect."),
          async function () {
            stop.disabled = true;
            try { await C.post("/api/e2/admin/shutdown", {}); } catch (e) { /* 进程退出会断开请求 */ }
            document.body.innerHTML = '<div style="max-width:560px;margin:18vh auto;font-family:inherit;' +
              'color:#2c3a30;line-height:1.8"><h2>' + esc(L("服务已停止", "Service stopped")) + "</h2><p>" +
              esc(L("可双击桌面“CropGuard 一键启动”重新启动。", "Use the desktop launcher to start again.")) +
              "</p></div>";
          }, L("关闭", "Stop"));
      };
    } catch (e) { box.innerHTML = C.errorBox(e.message); }
  }

  async function adminUsage() {
    var box = document.getElementById("adBody");
    try {
      var d = await C.get("/api/e2/admin/usage");
      var recent = d.recent_days || [];
      box.innerHTML = panel(L("用量", "Usage"),
        '<div class="summary-grid">' +
        C.metric(L("识别次数", "Diagnoses"), String(d.diagnoses)) +
        C.metric(L("建议次数", "Advices"), String(d.advices)) +
        C.metric(L("账号数", "Accounts"), String(d.users)) +
        C.metric(L("知识条目", "Knowledge entries"), String(d.kb_entries)) + "</div>" +
        C.table([L("日期", "Date"), L("识别次数", "Diagnoses")],
          recent.map(function (r) { return { cells: [esc(r.d), esc(r.n)] }; })), "");
    } catch (e) { box.innerHTML = C.errorBox(e.message); }
  }

  /* ---------------- 辅助：状态文案 ---------------- */
  var LEVEL_SHORT = {
    low: ["低", "Low"], medium: ["中", "Medium"], high: ["高", "High"]
  };
  function trendCn(v) {
    return { flat: L("平稳", "Flat"), rising: L("上升", "Rising"),
             falling: L("下降", "Falling") }[v] || (v || "—");
  }
  function warnStatus(s) {
    return { active: L("有效", "Active"), closed: L("已关闭", "Closed"),
             disposed: L("已处置", "Disposed") }[s] || (s || "—");
  }
  function diagStatusText(s) {
    var m = { supported: ["已支持", "Supported"], low_confidence: ["低可信", "Low confidence"],
              healthy: ["健康", "Healthy"], pest: ["虫害", "Pest"] }[s];
    return m ? L(m[0], m[1]) : (s || "—");
  }
  function levelShort(l) {
    return { low: L("低", "Low"), medium: L("中", "Medium"), high: L("高", "High") }[l] || (l || "—");
  }
  function statusText(s) {
    var map = {
      ok: [ "正常", "OK"], stale: ["已过期", "Stale"], idle: ["未运行", "Idle"],
      not_connected: ["未接入", "Not connected"], on_demand: ["按需获取", "On demand"],
      running: ["运行中", "Running"], failed: ["失败", "Failed"]
    };
    var m = map[s];
    return m ? L(m[0], m[1]) : (s || "—");
  }

  window.PAGES = PAGES;
  window.CG_PAGES = PAGES;
  // 图表渲染测试入口：只暴露纯渲染函数，不改变页面行为
  window.CG_CHART = { panel: forecastPanel, trend: trendChart };
  // 退出/换账号时清空本页缓存，避免把上一个账号的识别结果留在界面上
  window.CG_RESET = function () { S.file = null; S.result = null; S.filters = null; };
})();
