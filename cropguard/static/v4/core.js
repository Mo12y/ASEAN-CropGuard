/* ============================================================
   东盟农卫 CropGuard v4 · 核心：API / 路由 / 语言 / 组件
   ============================================================ */
(function () {
  "use strict";

  var LEVEL = { urgent: "紧急", warning: "预警", watch: "观察", info: "提示", none: "无" };
  var LEVEL_EN = { urgent: "Urgent", warning: "Warning", watch: "Watch", info: "Info", none: "None" };
  var SCOPE = { plant: "单株", field: "地块", region: "区域" };
  var SCOPE_EN = { plant: "Plant", field: "Field", region: "Region" };
  var TYPE = { diagnosis: "诊断预警", trend: "地块趋势", region_hint: "区域提示" };
  var TYPE_EN = { diagnosis: "Diagnosis", trend: "Field trend", region_hint: "Regional hint" };
  var STATUS = { pending: "待确认", acknowledged: "处理中", disposed: "已处置", closed: "已关闭" };
  var STATUS_EN = { pending: "Pending", acknowledged: "In progress", disposed: "Disposed", closed: "Closed" };
  var CROP = { rice: "水稻", durian: "榴莲", coffee: "咖啡", banana: "香蕉", cassava: "木薯" };
  var CROP_EN = { rice: "Rice", durian: "Durian", coffee: "Coffee", banana: "Banana", cassava: "Cassava" };
  var CROP_VI = { rice: "Lúa", durian: "Sầu riêng", cassava: "Sắn" };
  var CROP_TH = { rice: "ข้าว", durian: "ทุเรียน", cassava: "มันสำปะหลัง" };
  var CROP_ID = { rice: "Padi", durian: "Durian", cassava: "Ubi kayu" };
  var CROP_MS = { rice: "Padi", durian: "Durian", cassava: "Ubi kayu" };
  var COUNTRY_VI = { VN: "Việt Nam", TH: "Thái Lan", PH: "Philippines", MY: "Malaysia", ID: "Indonesia", KH: "Campuchia" };
  var COUNTRY_TH = { VN: "เวียดนาม", TH: "ไทย", PH: "ฟิลิปปินส์", MY: "มาเลเซีย", ID: "อินโดนีเซีย", KH: "กัมพูชา" };
  var COUNTRY_ID = { VN: "Vietnam", TH: "Thailand", PH: "Filipina", MY: "Malaysia", ID: "Indonesia", KH: "Kamboja" };
  var COUNTRY_MS = { VN: "Vietnam", TH: "Thailand", PH: "Filipina", MY: "Malaysia", ID: "Indonesia", KH: "Kemboja" };
  var GROUP = { situation: "monitor", diagnose: "diagnose", cases: "cases", models: "analysis", audit: "analysis", admin: "admin" };
  var ORDER = ["diagnose", "cases", "situation", "audit", "models", "admin"];

  var T = {
    zh: {
      nav_situation: "数据管理", nav_diagnose: "识别预警", nav_warnings: "预警记录", nav_cases: "识别记录",
      nav_models: "模型评估", nav_audit: "知识覆盖", nav_admin: "系统管理",
      g_monitor: "数据", g_diagnose: "识别", g_cases: "记录", g_analysis: "分析", g_admin: "管理",
      all: "全部", refresh: "刷新", loading: "加载中", error: "请求失败", no_data: "暂无数据",
      save: "保存", cancel: "取消", close: "关闭", confirm: "确认", search: "搜索", reset: "重置",
      export: "导出", back: "返回", view: "查看", actions: "建议动作", status: "状态", level: "等级",
      type: "类型", source: "来源", time: "时间", role: "角色", account: "账号", org: "组织",
      login: "登录", logout: "退出登录", register: "注册", password: "密码", username: "账号",
      note: "备注", outcome: "结果", deadline: "时限", trace: "追溯", count: "数量",
      level_info: "提示", level_watch: "观察", level_warning: "预警", level_urgent: "紧急", level_none: "无",
      status_pending: "待确认", status_acknowledged: "处理中", status_disposed: "已处置", status_closed: "已关闭",
      scope_plant: "单株", scope_field: "地块", scope_region: "区域",
      type_diagnosis: "诊断预警", type_trend: "地块趋势", type_region_hint: "区域提示",
      crop_rice: "水稻", crop_durian: "榴莲", crop_cassava: "木薯",
      country: "国家", province: "省/州", county: "县/乡镇", field: "地块", crop: "作物", disease: "病害",
      confidence: "置信度", batch: "批次", batches: "图包批次", batch_id: "批次号", batch_status: "批次状态",
      upload: "上传", choose_image: "选择图片", choose_files: "选择图包",
      diagnosis: "识别结果", status_trusted: "可信", status_review: "建议复核", status_rejected: "无法判断",
      auto_crop: "自动识别作物", start: "开始识别", reupload: "重新上传",
      need_review: "需要复核", smart: "智能分析", show_cam: "显示关注区域", hide_cam: "隐藏关注区域",
      tech: "技术详情", recent: "最近识别", observed: "已转观测", view_warning: "查看关联预警",
      advice: "处理建议", risk: "风险", why: "判断依据", action_role: "执行角色",
      single: "单张识别", pack: "图包导入", manifest: "清单文件", manifest_hint: "CSV / JSON，含文件名、时间、国家、省县、作物、地块",
      template: "下载清单模板", upload_batch: "开始导入", validation: "校验与进度", failed: "失败项", retry: "重跑失败项",
      results: "识别结果", summary: "批次摘要", files: "文件", success: "成功", duplicate: "重复",
      queue: "预警队列", active: "进行中", history: "历史", pending: "待确认", disposed: "已处置",
      judge: "判断", evidence: "证据", lifecycle: "生命周期", nearby: "同省预警", lineage: "追溯链路",
      ack: "确认", dispose: "标记处置", close_warning: "关闭预警", disposition: "处置动作",
      outcome_confirmed: "确认发生", outcome_false_positive: "误报", outcome_handled: "已处理", outcome_ignored: "忽略",
      act_field_check: "田间核查", act_scouting: "踏查", act_control: "防治", act_sample: "取样", act_monitor: "持续监测",
      recognition: "识别模型", risk_rule: "风险分级", field_trend: "地块趋势", throughput: "批量处理",
      macro_f1: "宏平均 F1", accuracy: "准确率", calibration: "校准 ECE", triage: "分诊",
      pr_auc: "PR-AUC", brier: "Brier", precision: "精确率", recall: "召回率", lead_time: "提前量",
      false_alarm: "误报/季", baseline: "基线", delta: "差值", negative_control: "负对照",
      horizon: "步长", model_version: "模型版本", data_version: "数据版本", version: "版本",
      coverage: "覆盖", countries: "国家", provinces: "省/州", counties: "县/乡镇",
      dashboard: "概览", users: "用户", catalog: "数据目录", llm: "智能分析配额", audit: "审计流水",
      approved: "已通过", approve: "通过", role_field: "普通用户", role_analyst: "分析员", role_admin: "管理员",
      pending_review: "待审核", disabled: "已停用", enabled: "已启用",
      daily_limit: "每日上限", monthly_limit: "每月上限", per_user: "每用户每日", max_tokens: "单次 token",
      timeout: "超时(秒)", retry_n: "重试次数", fallback: "失败回退", usage: "使用量",
      configured: "已配置", unconfigured: "未配置", rule_mode: "规则研判", model_mode: "模型研判",
      data_range: "时间范围", support: "支持状态", supported: "支持", planned: "规划中", out_scope: "范围外",
      disease_items: "作物与病害", sources: "数据来源", batch_list: "批次列表", view_all: "查看全部",
      today: "今天", week: "周", step: "步", days: "天", minutes: "分钟", hours: "小时",
      total: "共", page: "页", prev: "上一页", next: "下一页", no_records: "暂无记录",
      queue_empty: "当前没有待处置预警", all_clear: "本轮巡检无新增预警",
      field_series: "地块观测", field_trend_title: "地块趋势预警",
      probability: "概率", threshold: "阈值", uncertainty: "不确定性", observed_week: "观测周",
      image: "图片", sha: "SHA256", file: "文件", error_code: "错误码", reason: "原因",
      registration_closed: "当前未开放注册", register_ok: "注册成功，等待管理员审核",
      registered: "注册", pending_approval: "待审核", no_permission: "当前角色无权访问",
      batch_overview: "批次概况", latest_batch: "最近批次",
      login_sub: "CropGuard", change_lang: "语言", my_account: "我的账号",
      accept: "确定", required: "必填", optional: "可选", delete: "删除", edit: "编辑",
      source_rule: "规则", source_model: "模型", confidence_short: "置信度",
      check: "检查", ok: "正常", issues: "问题", system_check: "一致性检查",
      version_data: "数据", version_model: "识别模型", version_kb: "知识库", version_trend: "地块趋势",
      field_detail: "地块详情", bs_pending: "待处理", bs_validating: "校验中", bs_processing: "识别中",
      bs_done: "已完成", bs_partial: "部分完成", bs_failed: "失败"
    },
    en: {
      nav_situation: "Data", nav_diagnose: "Diagnosis & warning", nav_warnings: "Warning records", nav_cases: "Records",
      nav_models: "Models", nav_audit: "Knowledge coverage", nav_admin: "Admin",
      g_monitor: "Data", g_diagnose: "Diagnosis", g_cases: "Records", g_analysis: "Analysis", g_admin: "Admin",
      all: "All", refresh: "Refresh", loading: "Loading", error: "Request failed", no_data: "No data",
      save: "Save", cancel: "Cancel", close: "Close", confirm: "Confirm", search: "Search", reset: "Reset",
      export: "Export", back: "Back", view: "View", actions: "Recommended actions", status: "Status", level: "Level",
      type: "Type", source: "Source", time: "Time", role: "Role", account: "Account", org: "Organisation",
      login: "Sign in", logout: "Sign out", register: "Register", password: "Password", username: "Account",
      note: "Note", outcome: "Outcome", deadline: "Deadline", trace: "Trace", count: "Count",
      level_info: "Info", level_watch: "Watch", level_warning: "Warning", level_urgent: "Urgent", level_none: "None",
      status_pending: "Pending", status_acknowledged: "In progress", status_disposed: "Disposed", status_closed: "Closed",
      scope_plant: "Plant", scope_field: "Field", scope_region: "Region",
      type_diagnosis: "Diagnosis", type_trend: "Field trend", type_region_hint: "Regional hint",
      crop_rice: "Rice", crop_durian: "Durian", crop_cassava: "Cassava",
      country: "Country", province: "Province", county: "District", field: "Field", crop: "Crop", disease: "Disease",
      confidence: "Confidence", batch: "Batch", batches: "Batches", batch_id: "Batch ID", batch_status: "Batch status",
      upload: "Upload", choose_image: "Choose image", choose_files: "Choose image pack",
      diagnosis: "Result", status_trusted: "Trusted", status_review: "Needs review", status_rejected: "Uncertain",
      auto_crop: "Auto crop", start: "Analyse", reupload: "Upload again",
      need_review: "Needs review", smart: "Smart advice", show_cam: "Show focus area", hide_cam: "Hide focus area",
      tech: "Technical details", recent: "Recent recognitions", observed: "Converted to observation", view_warning: "Open warning",
      advice: "Actions", risk: "Risk", why: "Reason", action_role: "Owner",
      single: "Single image", pack: "Image pack", manifest: "Manifest", manifest_hint: "CSV / JSON with filename, time, country, province, district, crop, field",
      template: "Download template", upload_batch: "Start import", validation: "Validation and progress", failed: "Failed items", retry: "Retry failed",
      results: "Results", summary: "Batch summary", files: "Files", success: "Succeeded", duplicate: "Duplicate",
      queue: "Warning queue", active: "Active", history: "History", pending: "Pending", disposed: "Disposed",
      judge: "Assessment", evidence: "Evidence", lifecycle: "Lifecycle", nearby: "Warnings nearby", lineage: "Lineage",
      ack: "Acknowledge", dispose: "Mark disposed", close_warning: "Close warning", disposition: "Disposition",
      outcome_confirmed: "Confirmed", outcome_false_positive: "False positive", outcome_handled: "Handled", outcome_ignored: "Ignored",
      act_field_check: "Field check", act_scouting: "Scouting", act_control: "Control", act_sample: "Sampling", act_monitor: "Monitor",
      recognition: "Recognition", risk_rule: "Risk grading", field_trend: "Field trend", throughput: "Batch processing",
      macro_f1: "Macro F1", accuracy: "Accuracy", calibration: "Calibration ECE", triage: "Triage",
      pr_auc: "PR-AUC", brier: "Brier", precision: "Precision", recall: "Recall", lead_time: "Lead time",
      false_alarm: "False alarms / season", baseline: "Baseline", delta: "Delta", negative_control: "Negative control",
      horizon: "Step", model_version: "Model", data_version: "Data", version: "Version",
      coverage: "Coverage", countries: "Countries", provinces: "Provinces", counties: "Districts",
      dashboard: "Overview", users: "Users", catalog: "Data catalogue", llm: "Smart advice quota", audit: "Audit log",
      approved: "Approved", approve: "Approve", role_field: "User", role_analyst: "Analyst", role_admin: "Administrator",
      pending_review: "Pending", disabled: "Disabled", enabled: "Enabled",
      daily_limit: "Daily limit", monthly_limit: "Monthly limit", per_user: "Per user / day", max_tokens: "Max tokens",
      timeout: "Timeout (s)", retry_n: "Retries", fallback: "Fallback", usage: "Usage",
      configured: "Configured", unconfigured: "Not configured", rule_mode: "Rule-based", model_mode: "Model-based",
      data_range: "Time range", support: "Support", supported: "Supported", planned: "Planned", out_scope: "Out of scope",
      disease_items: "Crops and diseases", sources: "Data sources", batch_list: "Batch list", view_all: "View all",
      today: "Today", week: "week", step: "step", days: "days", minutes: "min", hours: "h",
      total: "Total", page: "Page", prev: "Prev", next: "Next", no_records: "No records",
      queue_empty: "No open warnings", all_clear: "No new warnings in this round",
      field_series: "Field observations", field_trend_title: "Field trend warning",
      probability: "Probability", threshold: "Threshold", uncertainty: "Uncertainty", observed_week: "Observed week",
      image: "Image", sha: "SHA256", file: "File", error_code: "Error code", reason: "Reason",
      registration_closed: "Registration is closed", register_ok: "Registered, waiting for approval",
      registered: "Registered", pending_approval: "Pending approval", no_permission: "Your role cannot access this page",
      batch_overview: "Batch overview", latest_batch: "Latest batch",
      login_sub: "CropGuard", change_lang: "Language", my_account: "My account",
      accept: "OK", required: "Required", optional: "Optional", delete: "Delete", edit: "Edit",
      source_rule: "Rule", source_model: "Model", confidence_short: "Confidence",
      check: "Check", ok: "OK", issues: "Issues", system_check: "Consistency checks",
      version_data: "Data", version_model: "Recognition", version_kb: "Knowledge", version_trend: "Field trend",
      field_detail: "Field detail", bs_pending: "Queued", bs_validating: "Validating", bs_processing: "Recognising",
      bs_done: "Done", bs_partial: "Partial", bs_failed: "Failed"
    }
  };

  // 越南/泰/印尼/马来：先覆盖导航、等级、状态、作物、国家名与常用动作，其余回退英文
  var LOCAL = {
    vi: {
      nav_situation: "Tình hình", nav_diagnose: "Chẩn đoán & cảnh báo", nav_warnings: "Bản ghi cảnh báo", nav_cases: "Hồ sơ chẩn đoán",
      nav_models: "Mô hình", nav_audit: "Độ phủ kiến thức", nav_admin: "Quản trị",
      g_monitor: "Theo dõi", g_diagnose: "Chẩn đoán", g_cases: "Hồ sơ", g_analysis: "Phân tích", g_admin: "Quản trị",
      level_info: "Thông tin", level_watch: "Theo dõi", level_warning: "Cảnh báo", level_urgent: "Khẩn cấp", level_none: "Không",
      status_pending: "Chờ xác nhận", status_acknowledged: "Đang xử lý", status_disposed: "Đã xử lý", status_closed: "Đã đóng",
      crop_rice: "Lúa", crop_durian: "Sầu riêng", crop_cassava: "Sắn",
      country: "Quốc gia", province: "Tỉnh", county: "Huyện", crop: "Cây trồng", disease: "Bệnh",
      login: "Đăng nhập", logout: "Đăng xuất", refresh: "Làm mới", all: "Tất cả", export: "Xuất",
      situation: "Tình hình", diagnose: "Chẩn đoán", cases: "Cảnh báo", models: "Mô hình", audit: "Truy xuất", admin: "Quản trị"
    },
    th: {
      nav_situation: "สถานการณ์", nav_diagnose: "วินิจฉัยและแจ้งเตือน", nav_warnings: "บันทึกการแจ้งเตือน", nav_cases: "บันทึกการวินิจฉัย",
      nav_models: "แบบจำลอง", nav_audit: "ความครอบคลุมองค์ความรู้", nav_admin: "ผู้ดูแลระบบ",
      g_monitor: "ติดตาม", g_diagnose: "วินิจฉัย", g_cases: "บันทึก", g_analysis: "วิเคราะห์", g_admin: "ผู้ดูแล",
      level_info: "ข้อมูล", level_watch: "เฝ้าระวัง", level_warning: "แจ้งเตือน", level_urgent: "เร่งด่วน", level_none: "ไม่มี",
      status_pending: "รอยืนยัน", status_acknowledged: "กำลังดำเนินการ", status_disposed: "ดำเนินการแล้ว", status_closed: "ปิดแล้ว",
      crop_rice: "ข้าว", crop_durian: "ทุเรียน", crop_cassava: "มันสำปะหลัง", refresh: "รีเฟรช",
      country: "ประเทศ", province: "จังหวัด", county: "อำเภอ", crop: "พืช", disease: "โรค",
      login: "เข้าสู่ระบบ", logout: "ออกจากระบบ", refresh: "รีเฟรช", all: "ทั้งหมด", export: "ส่งออก"
    },
    id: {
      nav_situation: "Situasi", nav_diagnose: "Diagnosis & peringatan", nav_warnings: "Riwayat peringatan", nav_cases: "Catatan diagnosis",
      nav_models: "Model", nav_audit: "Cakupan pengetahuan", nav_admin: "Administrasi",
      g_monitor: "Pantau", g_diagnose: "Diagnosis", g_cases: "Catatan", g_analysis: "Analisis", g_admin: "Admin",
      level_info: "Info", level_watch: "Pantau", level_warning: "Peringatan", level_urgent: "Darurat", level_none: "Tidak ada",
      status_pending: "Menunggu", status_acknowledged: "Diproses", status_disposed: "Ditangani", status_closed: "Ditutup",
      crop_rice: "Padi", crop_durian: "Durian", crop_cassava: "Ubi kayu",
      country: "Negara", province: "Provinsi", county: "Kabupaten", crop: "Tanaman", disease: "Penyakit",
      login: "Masuk", logout: "Keluar", refresh: "Muat ulang", all: "Semua", export: "Ekspor"
    },
    ms: {
      nav_situation: "Situasi", nav_diagnose: "Diagnosis & amaran", nav_warnings: "Rekod amaran", nav_cases: "Rekod diagnosis",
      nav_models: "Model", nav_audit: "Liputan pengetahuan", nav_admin: "Pentadbiran",
      g_monitor: "Pantau", g_diagnose: "Diagnosis", g_cases: "Rekod", g_analysis: "Analisis", g_admin: "Admin",
      level_info: "Maklumat", level_watch: "Pantau", level_warning: "Amaran", level_urgent: "Segera", level_none: "Tiada",
      status_pending: "Menunggu", status_acknowledged: "Diproses", status_disposed: "Diurus", status_closed: "Ditutup",
      crop_rice: "Padi", crop_durian: "Durian", crop_cassava: "Ubi kayu",
      country: "Negara", province: "Negeri", county: "Daerah", crop: "Tanaman", disease: "Penyakit",
      login: "Masuk", logout: "Keluar", refresh: "Muat semula", all: "Semua", export: "Eksport"
    }
  };

  var LANG_NAME = { zh: "中文", en: "English", vi: "Tiếng Việt", th: "ไทย", id: "Bahasa Indonesia", ms: "Bahasa Melayu" };
  // 四种东盟语言先以本地词典覆盖导航、状态、作物与常用动作，缺词回退英文。
  Object.keys(LOCAL).forEach(function (lang) {
    T[lang] = Object.assign({}, T.en, LOCAL[lang]);
  });
  var FALLBACK_LANGS = {};
  function dictLang() { return FALLBACK_LANGS[state.lang] ? "en" : state.lang; }

  var state = {
    lang: localStorage.getItem("cg_lang") || "zh",
    csrf: null, user: null, role: null, nickname: null, org: null, province: null,
    meta: null, page: "diagnose", params: {}, geojson: null,
    env: "operational",
    renderToken: 0, cache: {}
  };
  if (!T[state.lang]) state.lang = "zh";

  function t(key) {
    var lang = dictLang();
    var dict = (window.CG_I18N && window.CG_I18N[lang]) || {};
    if (dict[key] != null) return dict[key];
    if (T[lang] && T[lang][key] != null) return T[lang][key];
    if (T.en[key] != null) return T.en[key];
    return T.zh[key] != null ? T.zh[key] : key;
  }
  function levelLabel(l) {
    var v = t("level_" + l);
    return v && v !== "level_" + l ? v : (LEVEL[l] || l || "—");
  }
  function scopeLabel(s) {
    var v = t("scope_" + s);
    return v && v !== "scope_" + s ? v : (SCOPE[s] || s || "—");
  }
  function typeLabel(x) {
    var v = t("type_" + x);
    return v && v !== "type_" + x ? v : (TYPE[x] || x || "—");
  }
  function statusLabel(s) {
    var v = t("status_" + s);
    return v && v !== "status_" + s ? v : (STATUS[s] || s || "—");
  }
  function taskLabel(s) {
    var v = t("task_" + s);
    return v && v !== "task_" + s ? v : (s || "—");
  }
  function diseaseName(crop, key) {
    if (!key) return "—";
    if (state.lang === "zh") {
      var zh = (state.meta && state.meta.zh && state.meta.zh[crop]) || {};
      if (zh[key]) return zh[key];
    }
    var local = (window.CG_I18N_NAMES && window.CG_I18N_NAMES.disease &&
                 window.CG_I18N_NAMES.disease[state.lang]) || {};
    if (local[key]) return local[key];
    var en = (state.meta && state.meta.en && state.meta.en[crop]) || {};
    return en[key] || key;
  }
  function cropLabel(c) {
    if (state.lang === "en" || FALLBACK_LANGS[state.lang]) return CROP_EN[c] || c || "—";
    return CROP[c] || c || "—";
  }
  function countryName(code, fallback) {
    if (FALLBACK_LANGS[state.lang]) return fallback || code;
    var arr = (state.meta && state.meta.countries) || [];
    for (var i = 0; i < arr.length; i++) {
      if (arr[i].code === code) return state.lang === "zh" ? arr[i].name : (arr[i].name_en || arr[i].name);
    }
    return fallback || code || "—";
  }
  function provinceName(key) {
    var arr = (state.meta && state.meta.provinces) || [];
    for (var i = 0; i < arr.length; i++) {
      if (arr[i].region_id === key || arr[i].key === key) {
        return state.lang === "zh" ? arr[i].name : (arr[i].name_en || arr[i].name);
      }
    }
    return key || "—";
  }
  function countyName(key) {
    var arr = (state.meta && state.meta.provinces) || [];
    for (var i = 0; i < arr.length; i++) {
      var cs = arr[i].counties || [];
      for (var j = 0; j < cs.length; j++) {
        if (cs[j].key === key) return state.lang === "zh" ? cs[j].name : (cs[j].name_en || cs[j].name);
      }
    }
    return key || "—";
  }
  function cropName(c) { return cropLabel(c); }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (m) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m];
    });
  }
  function pct(x, d) { return x == null || !isFinite(x) ? "—" : (Number(x) * 100).toFixed(d == null ? 1 : d) + "%"; }
  function confidencePct(x) { return x == null || !isFinite(x) ? "—" : Math.round(Number(x) * 100) + "%"; }
  function batchStatusLabel(s) {
    var keys = { pending: "bs_pending", validating: "bs_validating", processing: "bs_processing",
                 done: "bs_done", partial: "bs_partial", failed: "bs_failed" };
    return t(keys[s] || "bs_pending");
  }
  function num(x, d) { return x == null || !isFinite(x) ? "—" : Number(x).toFixed(d == null ? 2 : d); }
  function dateStr(s) { return s ? String(s).slice(0, 10) : "—"; }
  function timeStr(s) { return s ? String(s).replace("T", " ").slice(0, 16) : "—"; }
  function relTime(s) {
    if (!s) return "—";
    var t0 = new Date(String(s).replace(" ", "T")).getTime();
    if (!isFinite(t0)) return String(s).slice(0, 16);
    var d = Math.max(0, Date.now() - t0), h = d / 3.6e6;
    if (h < 1) return Math.round(d / 6e4) + "m";
    if (h < 24) return Math.round(h) + "h";
    return Math.round(h / 24) + "d";
  }
  function compact(n) {
    if (n == null) return "—";
    if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
    if (n >= 1e4) return (n / 1e3).toFixed(1) + "k";
    return String(n);
  }
  function levelColor(l) {
    return { urgent: "#922f22", warning: "#a1502c", watch: "#78866c", info: "#b9ad92", none: "#b9ad92" }[l] || "#b9ad92";
  }
  function toggle(sel, cls) {
    var el = document.querySelector(sel);
    if (el) el.classList.toggle(cls || "hidden");
  }
  function hide(sel) {
    var el = document.querySelector(sel);
    if (el) el.classList.add("hidden");
  }

  /* ---------------- API ---------------- */
  var ENV_LABEL = { operational: "正式环境", staging: "试运行环境", scenario: "场景环境" };
  var ENV_LABEL_EN = { operational: "Operational", staging: "Staging", scenario: "Scenario" };
  function envLabel(env) {
    env = env || state.env;
    return state.lang === "zh" ? (ENV_LABEL[env] || env) : (ENV_LABEL_EN[env] || env);
  }
  function withEnv(path, opts) {
    // early2 只有一个运行环境：不再向请求追加 environment 参数（切换控件已禁用）
    return path;
  }
  async function api(path, opts) {
    opts = opts || {};
    path = withEnv(path, opts);
    var headers = Object.assign({}, opts.headers || {});
    if (opts.body && !(opts.body instanceof FormData)) headers["Content-Type"] = "application/json";
    if (opts.method && opts.method !== "GET" && opts.method !== "HEAD") {
      // 以 cookie 为准：多标签页/长时间挂页时，内存里的 csrf 会过期，cookie 才是服务端当前值
      headers["X-CSRF-Token"] = (document.cookie.match(/cg_csrf=([^;]+)/) || [])[1] || state.csrf || "";
    }
    var r = await fetch(path, Object.assign({ credentials: "same-origin" }, opts, { headers: headers }));
    if (r.status === 401) { showLogin(); throw new Error(t("error")); }
    var ct = r.headers.get("content-type") || "";
    var body = ct.indexOf("application/json") >= 0 ? await r.json() : await r.text();
    if (!r.ok) {
      var msg = body && body.detail ? body.detail : (typeof body === "string" ? body.slice(0, 180) : t("error"));
      throw new Error(msg);
    }
    return body;
  }
  function get(p) { return api(p); }
  function post(p, b) { return api(p, { method: "POST", body: b == null ? undefined : (b instanceof FormData ? b : JSON.stringify(b)) }); }
  function put(p, b) { return api(p, { method: "PUT", body: JSON.stringify(b) }); }
  function patch(p, b) { return api(p, { method: "PATCH", body: JSON.stringify(b) }); }

  /* ---------------- 通用组件 ---------------- */
  function toast(msg, err) {
    var w = document.getElementById("toasts");
    var d = document.createElement("div");
    d.className = "toast" + (err ? " err" : "");
    d.textContent = msg;
    w.appendChild(d);
    setTimeout(function () { d.remove(); }, 3800);
  }
  function loading(text) { return '<div class="loading"><span class="spinner"></span>' + esc(text || t("loading")) + "</div>"; }
  function errorBox(msg) { return '<div class="err-box">' + esc(msg || t("error")) + "</div>"; }
  function emptyBox(title, sub) { return '<div class="empty"><b>' + esc(title || t("no_data")) + "</b>" + esc(sub || "") + "</div>"; }
  function badge(level, text) { return '<span class="badge ' + esc(level || "none") + '">' + esc(text || levelLabel(level)) + "</span>"; }
  function typeBadge(type) { return '<span class="badge type ' + esc(type || "") + '">' + esc(typeLabel(type)) + "</span>"; }
  function statusBadge(s) {
    var cls = s === "closed" ? "info" : s === "disposed" ? "watch" : s === "acknowledged" ? "soft" : "info";
    return '<span class="badge ' + cls + '">' + esc(statusLabel(s)) + "</span>";
  }
  function scopeBadge(s) { return '<span class="tag">' + esc(scopeLabel(s)) + "</span>"; }
  function sourceTag(type) {
    var map = { diagnosis: "src-diag", trend: "src-trend", region_hint: "src-region" };
    return '<span class="src ' + (map[type] || "") + '">' + esc(typeLabel(type)) + "</span>";
  }
  function panel(title, body, opts) {
    opts = opts || {};
    return '<section class="panel ' + (opts.cls || "") + '">' +
      '<div class="panel-hd"><h2>' + esc(title) + "</h2>" + (opts.sub ? '<span class="sub">' + esc(opts.sub) + "</span>" : "") + "</div>" +
      '<div class="panel-bd ' + (opts.bodyCls || "") + '">' + body + "</div>" +
      (opts.foot ? '<div class="panel-foot">' + opts.foot + "</div>" : "") + "</section>";
  }
  function metric(k, v, d, cls) {
    return '<div class="metric ' + (cls || "") + '"><div class="k">' + esc(k) + '</div><div class="v">' + esc(v) +
      "</div>" + (d ? '<div class="d">' + esc(d) + "</div>" : "") + "</div>";
  }
  function selectField(label, id, options, value) {
    return '<div class="field"><label for="' + id + '">' + esc(label) + '</label><select class="select" id="' + id + '">' +
      options.map(function (o) { return '<option value="' + esc(o.v) + '"' + (String(o.v) === String(value) ? " selected" : "") + ">" + esc(o.t) + "</option>"; }).join("") +
      "</select></div>";
  }
  function table(headers, rows, opts) {
    opts = opts || {};
    var head = "<tr>" + headers.map(function (h) { return "<th>" + esc(h) + "</th>"; }).join("") + "</tr>";
    var body = rows.length ? rows.map(function (r) { return "<tr" + (r.attr || "") + ">" + r.cells.map(function (c, i) {
      return '<td class="' + (i === 0 ? "num" : "") + '">' + c + "</td>";
    }).join("") + "</tr>"; }).join("") : '<tr><td colspan="' + headers.length + '">' + esc(t("no_records")) + "</td></tr>";
    return '<div class="table-wrap' + (opts.cls ? " " + opts.cls : "") + '"><table class="table"><thead>' + head + "</thead><tbody>" + body + "</tbody></table></div>";
  }

  /* ---------------- 图表（内联 SVG，无外部依赖） ---------------- */
  function barChart(items, opts) {
    opts = opts || {};
    var W = opts.width || 520, H = opts.height || 150, pad = 22, n = Math.max(1, items.length);
    var max = Math.max.apply(null, items.map(function (x) { return Number(x.value) || 0; }).concat([1]));
    var bw = (W - pad * 2) / n;
    var s = '<svg class="chart" viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="none">';
    [0.25, 0.5, 0.75, 1].forEach(function (g) {
      var y = H - pad - g * (H - pad * 2);
      s += '<line x1="' + pad + '" y1="' + y + '" x2="' + (W - pad) + '" y2="' + y + '" class="chart-grid"/>';
    });
    items.forEach(function (it, i) {
      var v = Number(it.value) || 0;
      var h = v / max * (H - pad * 2);
      var x = pad + i * bw + bw * 0.18;
      var y = H - pad - h;
      s += '<rect x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + (bw * 0.64).toFixed(1) + '" height="' + h.toFixed(1) + '" fill="' + (it.color || "#456451") + '"/>';
      if (bw > 26) s += '<text x="' + (x + bw * 0.32).toFixed(1) + '" y="' + (H - pad + 12) + '" class="chart-label" text-anchor="middle">' + esc(it.label) + "</text>";
    });
    s += "</svg>";
    return s;
  }
  function lineChart(points, opts) {
    opts = opts || {};
    var W = opts.width || 520, H = opts.height || 150, pad = 20;
    if (!points.length) return emptyBox(t("no_data"));
    var max = Math.max.apply(null, points.map(function (p) { return Number(p.value) || 0; }).concat([1]));
    var s = '<svg class="chart" viewBox="0 0 ' + W + " " + H + '">';
    var coords = points.map(function (p, i) {
      var x = pad + i * (W - pad * 2) / Math.max(1, points.length - 1);
      var y = H - pad - (Number(p.value) || 0) / max * (H - pad * 2);
      return x.toFixed(1) + "," + y.toFixed(1);
    });
    s += '<polyline points="' + coords.join(" ") + '" class="chart-line"/>';
    points.forEach(function (p, i) {
      var xy = coords[i].split(",");
      s += '<circle cx="' + xy[0] + '" cy="' + xy[1] + '" r="2.6" class="chart-dot"/>';
    });
    s += "</svg>";
    return s;
  }
  function hbars(items) {
    var max = Math.max.apply(null, items.map(function (x) { return Number(x.value) || 0; }).concat([1]));
    return '<div class="hbars">' + items.map(function (it) {
      var v = Number(it.value) || 0;
      return '<div class="hbar"><span class="lbl">' + esc(it.label) + '</span><span class="track"><i style="width:' +
        Math.max(2, v / max * 100) + '%;background:' + (it.color || "#456451") + '"></i></span><span class="val">' + esc(it.text == null ? v : it.text) + "</span></div>";
    }).join("") + "</div>";
  }
  function donut(items) {
    var total = items.reduce(function (a, b) { return a + (Number(b.value) || 0); }, 0) || 1;
    var acc = 0, stops = [];
    items.forEach(function (it) {
      var start = acc / total * 360;
      acc += Number(it.value) || 0;
      var end = acc / total * 360;
      stops.push((it.color || "#456451") + " " + start.toFixed(1) + "deg " + end.toFixed(1) + "deg");
    });
    return '<div class="donut-wrap"><div class="donut" style="background:conic-gradient(' + stops.join(",") + ')">' +
      '<span><b>' + compact(total) + "</b><i>" + esc(t("total")) + "</i></span></div>" +
      '<div class="legend">' + items.map(function (it) {
        return '<div><i style="background:' + (it.color || "#456451") + '"></i><span>' + esc(it.label) + "</span><b>" + compact(it.value) + "</b></div>";
      }).join("") + "</div></div>";
  }
  function horizonBand(horizons) {
    if (!horizons || !horizons.length) return emptyBox(t("no_data"));
    return '<div class="hband">' + horizons.map(function (h) {
      var p = Math.round((h.probability || 0) * 100);
      return '<div class="hstep ' + esc(h.level) + '"><div class="hs-top"><b>+' + h.horizon + '</b><span>' + p + '%</span></div>' +
        '<span class="hs-track"><i style="height:' + Math.max(4, p) + '%"></i></span>' +
        '<div class="hs-bot">' + esc(levelLabel(h.level)) + "</div></div>";
    }).join("") + "</div>";
  }
  function stepsTimeline(events, status) {
    var order = ["pending", "acknowledged", "disposed", "closed"];
    var idx = Math.max(0, order.indexOf(status));
    var html = '<div class="steps">' + order.map(function (s, i) {
      var on = i <= idx;
      return '<div class="step"><div class="h">' + String(i + 1).padStart(2, "0") + "</div>" +
        '<div class="n" style="color:' + (on ? "var(--ink)" : "var(--line)") + '">' + esc(statusLabel(s)) + "</div>" +
        '<div class="bar"><i style="width:' + (on ? 100 : 0) + "%;background:" + (i === idx ? "var(--brick)" : "var(--olive)") + '"></i></div></div>';
    }).join("") + "</div>";
    if (events && events.length) {
      html += '<ul class="events mt12">' + events.slice().reverse().slice(0, 10).map(function (e) {
        var label = e.action || "";
        var map = { create: "创建", acknowledge: "确认", dispose: "处置", close: "关闭", trigger: "再次触发" };
        if (state.lang !== "en" && map[label]) label = map[label];
        return '<li><div class="a">' + esc(label) + " · " + esc(e.actor || "system") + '</div><div class="t">' + esc(timeStr(e.ts)) + "</div></li>";
      }).join("") + "</ul>";
    }
    return html;
  }

  /* ---------------- 地图（v5：国家填色 / 国家与省地图切换） ---------------- */
  function ensureGeo() {
    if (state.geojson) return Promise.resolve(state.geojson);
    if (state.cache.geo) return state.cache.geo;
    state.cache.geo = fetch("/static/v4/asean.geojson").then(function (r) { return r.json(); }).then(function (g) { state.geojson = g; return g; });
    return state.cache.geo;
  }
  function project(lng, lat) {
    var x = (lng - 94) / (142 - 94) * 720;
    var y = (24 - lat) / (24 + 11) * 400;
    return [x, y];
  }
  function geoPath(geom) {
    if (!geom) return "";
    var polys = geom.type === "Polygon" ? [geom.coordinates] : (geom.type === "MultiPolygon" ? geom.coordinates : []);
    var d = "";
    polys.forEach(function (poly) {
      poly.forEach(function (ring) {
        ring.forEach(function (pt, i) {
          var xy = project(pt[0], pt[1]);
          d += (i === 0 ? "M" : "L") + xy[0].toFixed(1) + "," + xy[1].toFixed(1);
        });
        d += "Z";
      });
    });
    return d;
  }
  function geoBounds(geom) {
    var minx = 1e9, miny = 1e9, maxx = -1e9, maxy = -1e9;
    var polys = geom.type === "Polygon" ? [geom.coordinates] : (geom.type === "MultiPolygon" ? geom.coordinates : []);
    polys.forEach(function (poly) { poly.forEach(function (ring) {
      ring.forEach(function (pt) {
        var xy = project(pt[0], pt[1]);
        minx = Math.min(minx, xy[0]); maxx = Math.max(maxx, xy[0]);
        miny = Math.min(miny, xy[1]); maxy = Math.max(maxy, xy[1]);
      });
    }); });
    return [minx, miny, maxx, maxy];
  }
  function stateColor(node) {
    if (node.has_warning) return levelColor(node.level === "urgent" ? "urgent" : "warning");
    if (node.has_assessment) return "#9db79a";
    if (node.has_observation) return "#c2d6dc";
    if (node.has_data) return "#ddd8c8";
    return "#efece2";
  }
  function mapShell(nodes, opts) {
    opts = opts || {};
    var W = 720, H = 400;
    var level = opts.level || "asean";
    var country = (opts.country || "").toUpperCase();
    var geo = state.geojson;
    var s = '<div class="map-shell" id="mapShell">';
    s += '<svg class="map-svg" viewBox="0 0 ' + W + " " + H + '" role="img">';
    s += '<defs><pattern id="noDataHatch" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="7" height="7" fill="#efece2"/><line x1="0" y1="0" x2="0" y2="7" stroke="#d6d0bf" stroke-width="2"/></pattern></defs>';
    var ownBounds = null;
    if (geo && geo.features) {
      geo.features.forEach(function (f) {
        var code = ((f.properties && f.properties.code) || "").toUpperCase();
        var node = null;
        for (var i = 0; i < nodes.length; i++) if ((nodes[i].code || "").toUpperCase() === code) node = nodes[i];
        var muted = level !== "asean" && code !== country;
        var fill = "#f3f0e7";
        var cls = "map-country";
        var attr = "";
        if (level === "asean") {
          if (node && node.has_data || (node && (node.has_assessment || node.has_warning || node.has_observation))) {
            fill = stateColor(node);
          } else {
            fill = "url(#noDataHatch)";
          }
          if (node && node.interactive) {
            cls += " interactive";
            attr = ' data-country="' + esc(code) + '"';
          }
        } else if (code === country) {
          fill = "#f7f4ea";
          ownBounds = geoBounds(f.geometry);
        } else {
          fill = "#f3f0e7";
          cls += " muted";
        }
        if (muted) cls += " muted";
        s += '<path class="' + cls + '"' + attr + ' d="' + geoPath(f.geometry) +
          '" style="fill:' + fill + '"/>';
      });
    }
    var drawNodes = nodes.map(function (n) {
      var lat = Number(n.lat), lng = Number(n.lng), xy = null;
      if (isFinite(lat) && isFinite(lng)) {
        xy = project(lng, lat);
      } else {
        var code = String(n.code || n.key || "").toUpperCase();
        var feature = null;
        if (geo && geo.features) {
          for (var fi = 0; fi < geo.features.length; fi++) {
            var ff = geo.features[fi];
            if (String((ff.properties || {}).code || "").toUpperCase() === code) { feature = ff; break; }
          }
        }
        if (feature) {
          var bb = geoBounds(feature.geometry);
          if (isFinite(bb[0]) && isFinite(bb[1]) && isFinite(bb[2]) && isFinite(bb[3])) {
            xy = [(bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2];
          }
        }
      }
      if (!xy || !isFinite(xy[0]) || !isFinite(xy[1])) return null;
      return { n: n, xy: [xy[0], xy[1]] };
    }).filter(Boolean);
    var pts = drawNodes.map(function (d) { return d.xy; });
    var vb = "0 0 " + W + " " + H;
    if (level !== "asean") {
      var bb = ownBounds || [1e9, 1e9, -1e9, -1e9];
      pts.forEach(function (p) {
        bb[0] = Math.min(bb[0], p[0]); bb[1] = Math.min(bb[1], p[1]);
        bb[2] = Math.max(bb[2], p[0]); bb[3] = Math.max(bb[3], p[1]);
      });
      if (!isFinite(bb[0]) || !isFinite(bb[1]) || !isFinite(bb[2]) || !isFinite(bb[3]) || bb[0] > bb[2] || bb[1] > bb[3]) {
        bb = [0, 0, W, H];
      }
      var pad = 56;
      var vw = Math.max(360, bb[2] - bb[0] + pad * 2);
      var vh = Math.max(200, bb[3] - bb[1] + pad * 2);
      if (vw / vh > W / H) vh = vw * H / W; else vw = vh * W / H;
      var cx = (bb[0] + bb[2]) / 2, cy = (bb[1] + bb[3]) / 2;
      vb = [cx - vw / 2, cy - vh / 2, vw, vh].map(function (v) { return v.toFixed(1); }).join(" ");
    }
    var minDist = level === "province" ? 18 : 26;
    for (var it = 0; it < 30; it++) {
      var moved = false;
      for (var i = 0; i < pts.length; i++) {
        for (var j = i + 1; j < pts.length; j++) {
          var dx = pts[j][0] - pts[i][0], dy = pts[j][1] - pts[i][1];
          var d = Math.sqrt(dx * dx + dy * dy) || 0.01;
          if (d < minDist) {
            var push = (minDist - d) / 2, ux = dx / d, uy = dy / d;
            pts[i][0] -= ux * push; pts[i][1] -= uy * push;
            pts[j][0] += ux * push; pts[j][1] += uy * push;
            moved = true;
          }
        }
      }
      if (!moved) break;
    }
    drawNodes.forEach(function (d, idx) {
      var n = d.n;
      var xy = d.xy;
      var color = stateColor(n);
      var r = level === "province" ? 4.6 : (level === "country" ? 5.4 : 6.4);
      var label = state.lang === "zh" ? (n.name || n.name_en || n.label || n.code || "")
        : (n.name_en || n.name || n.label || n.code || "");
      var count = Number(n.n_warnings || 0);
      s += '<g class="map-node" data-node="' + esc(n.key || n.code) + '" style="color:' + color + '">' +
        '<circle class="halo" cx="' + xy[0].toFixed(1) + '" cy="' + xy[1].toFixed(1) + '" r="' + (r + 3.2).toFixed(1) + '"/>' +
        '<circle class="core" cx="' + xy[0].toFixed(1) + '" cy="' + xy[1].toFixed(1) + '" r="' + r.toFixed(1) + '"/>' +
        (n.has_warning ? '<text x="' + xy[0].toFixed(1) + '" y="' + (xy[1] + 2.2).toFixed(1) + '" style="fill:#faf7ee;font-size:7.5px">' + count + "</text>" : "") +
        '<text class="name" x="' + (xy[0] + r + 4).toFixed(1) + '" y="' + (xy[1] + 3).toFixed(1) + '">' + esc(label) + "</text></g>";
    });
    s += "</svg>";
    s = s.replace('viewBox="0 0 720 400"', 'viewBox="' + vb + '"');
    s += '<div class="map-legend">' +
      '<b><i class="lg data"></i>' + esc(t("has_data")) + "</b>" +
      '<b><i class="lg assessment"></i>' + esc(t("has_assessment")) + "</b>" +
      '<b><i class="lg warning"></i>' + esc(t("has_warning")) + "</b>" +
      '<b><i class="lg observation"></i>' + esc(t("has_observation")) + "</b>" +
      "</div><div class=\"map-pop hidden\" id=\"mapPop\"></div></div>";
    return s;
  }
  function bindMap(main, onPick) {
    var shell = main.querySelector("#mapShell");
    if (!shell) return;
    shell.addEventListener("click", function (ev) {
      var c = ev.target.closest ? ev.target.closest(".map-country.interactive") : null;
      if (c) { onPick({ country: c.getAttribute("data-country") }); return; }
      var g = ev.target.closest ? ev.target.closest(".map-node") : null;
      if (g) onPick({ node: g.getAttribute("data-node") });
    });
  }

  /* ---------------- 路由 ---------------- */
  function PAGES() { return window.CG_PAGES || {}; }
  function parseHash() {
    var h = location.hash || "#/diagnose";
    var parts = h.replace(/^#\/?/, "").split("?");
    var page = parts[0] || "diagnose";
    var params = {};
    (parts[1] || "").split("&").filter(Boolean).forEach(function (kv) {
      var p = kv.split("=");
      params[decodeURIComponent(p[0])] = decodeURIComponent(p[1] || "");
    });
    if (!PAGES()[page]) page = "diagnose";
    return { page: page, params: params };
  }
  function allowed(page) {
    var el = document.querySelector('#nav a[data-page="' + page + '"]');
    return !el || el.style.display !== "none";
  }
  function firstAllowed() {
    for (var i = 0; i < ORDER.length; i++) if (allowed(ORDER[i])) return ORDER[i];
    return "diagnose";
  }
  async function route() {
    if (!state.user) return;
    var parsed = parseHash();
    var page = parsed.page;
    if (!allowed(page)) {
      // 无权限的地址不渲染旧内容：改到第一个可用页，由 hashchange 重新路由
      location.hash = "#/" + firstAllowed();
      return;
    }
    var token = ++state.renderToken;
    state.page = page; state.params = parsed.params;
    document.querySelectorAll("#nav a").forEach(function (a) { a.classList.toggle("active", a.dataset.page === page); });
    var groupKey = GROUP[page] || "monitor";
    var crumbGroup = document.getElementById("crumbGroup");
    if (crumbGroup) crumbGroup.textContent = t("g_" + groupKey);
    document.getElementById("crumbPage").textContent = t("nav_" + page);
    document.title = t("nav_" + page) + " · 东盟农卫 CropGuard";
    document.getElementById("rail").classList.remove("open");
    hide("#langMenu"); hide("#userMenu");
    closeDrawer(); closeModal();
    var main = document.getElementById("main");
    chartDisposeAll();
    main.innerHTML = loading();
    try {
      await PAGES()[page](main, parsed.params, token);
    } catch (e) {
      if (token !== state.renderToken) return;
      console.error(e);
      main.innerHTML = errorBox(e.message || String(e));
    }
  }
  function alive(token) { return token == null || token === state.renderToken; }
  function go(page, params) {
    var qs = params ? Object.keys(params).filter(function (k) { return params[k] != null && params[k] !== ""; })
      .map(function (k) { return encodeURIComponent(k) + "=" + encodeURIComponent(params[k]); }).join("&") : "";
    location.hash = "#/" + page + (qs ? "?" + qs : "");
  }

  /* ---------------- 弹层 ---------------- */
  function openDrawer(html) {
    var d = document.getElementById("drawer");
    d.innerHTML = '<button class="close" id="drawerClose">×</button>' + html;
    d.classList.remove("hidden");
    document.getElementById("overlay").classList.remove("hidden");
    document.getElementById("drawerClose").onclick = closeDrawer;
  }
  function closeDrawer() {
    document.getElementById("drawer").classList.add("hidden");
    document.getElementById("overlay").classList.add("hidden");
  }
  function openModal(html, onMount) {
    var w = document.getElementById("modalWrap");
    w.innerHTML = '<div class="modal">' + html + "</div>";
    w.classList.remove("hidden");
    if (onMount) onMount(w.querySelector(".modal"));
  }
  function closeModal() {
    var w = document.getElementById("modalWrap");
    w.classList.add("hidden"); w.innerHTML = "";
  }
  function confirmDialog(title, body, onOk, okText) {
    openModal("<h3>" + esc(title) + "</h3><p>" + esc(body || "") + '</p><div class="actions"><button class="btn" id="modalCancel">' +
      esc(t("cancel")) + '</button><button class="btn primary" id="modalOk">' + esc(okText || t("confirm")) + "</button></div>", function () {
        document.getElementById("modalCancel").onclick = closeModal;
        document.getElementById("modalOk").onclick = async function () {
          try { await onOk(); closeModal(); } catch (e) { toast(e.message || t("error"), true); }
        };
      });
  }

  /* ---------------- 登录/注册 ---------------- */
  function showLogin() {
    document.getElementById("login").classList.remove("hidden");
    document.getElementById("shell").classList.add("hidden");
    hide("#langMenu"); hide("#userMenu");
    setTimeout(function () { var el = document.getElementById("loginPass"); if (el) el.focus(); }, 50);
  }
  function showApp() {
    document.getElementById("login").classList.add("hidden");
    document.getElementById("shell").classList.remove("hidden");
  }
  function setLoginTab(reg) {
    document.getElementById("loginForm").classList.toggle("hidden", reg);
    document.getElementById("registerForm").classList.toggle("hidden", !reg);
    document.getElementById("toRegisterWrap").classList.toggle("hidden", reg);
    document.getElementById("loginMsg").textContent = "";
    document.getElementById("registerMsg").textContent = "";
  }
  async function doLogin(ev) {
    ev.preventDefault();
    var u = document.getElementById("loginUser").value.trim();
    var p = document.getElementById("loginPass").value;
    var msg = document.getElementById("loginMsg");
    msg.textContent = "";
    if (!u || !p) { msg.textContent = t("required"); return; }
    try {
      var r = await api("/api/e2/auth/login", { method: "POST", body: JSON.stringify({ username: u, password: p }) });
      state.csrf = r.csrf;
      state.user = (r.user && r.user.username) || u;
      state.role = roleOf(r.user);
      if (window.CG_RESET) window.CG_RESET();
      await boot();
    } catch (e) { msg.textContent = e.message || t("error"); }
  }
  // 后端只有 admin/user；前端沿用 V4 的 field 角色标识（data-roles 不动）
  function roleOf(user) {
    var r = (user && user.role) || "user";
    return r === "admin" ? "admin" : "field";
  }
  async function doRegister(ev) {
    // 注册入口已按产品决策隐藏，后端无注册接口：不发请求
    if (ev) ev.preventDefault();
    var msg = document.getElementById("registerMsg");
    if (msg) msg.textContent = t("registration_closed");
  }
  async function logout() {
    try { await post("/api/e2/auth/logout"); } catch (e) { }
    state.user = null; state.role = null; state.csrf = null;
    if (window.CG_RESET) window.CG_RESET();   // 清页面缓存的上一次识别结果，避免跨账号残留
    showLogin();
  }
  async function boot() {
    try {
      var st = await api("/api/e2/auth/me");
      if (!st.user) { showLogin(); return; }
      state.csrf = (document.cookie.match(/cg_csrf=([^;]+)/) || [])[1] || state.csrf;
      state.user = st.user.username;
      state.nickname = st.user.display_name || st.user.username;
      state.role = roleOf(st.user);
      var meta = await buildMeta();
      state.meta = meta;
      document.getElementById("userChip").textContent = state.nickname || state.user || "—";
      document.getElementById("userAvatar").textContent = (state.nickname || state.user || "?").slice(0, 1).toUpperCase();
      document.getElementById("upName").textContent = state.nickname || state.user || "—";
      document.getElementById("upRole").textContent = state.role === "admin" ? t("role_admin") : t("role_field");
      document.getElementById("upUser").textContent = state.user || "—";
      document.getElementById("upOrg").textContent = t("unassigned");
      document.getElementById("railOrg").textContent = "";
      applyRoleNav();
      applyStaticI18n();
      showApp();
      if (!location.hash || !allowed(parseHash().page)) location.hash = "#/" + firstAllowed();
      await route();
    } catch (e) {
      console.error(e);
      showLogin();
      document.getElementById("loginMsg").textContent = e.message || t("error");
    }
  }
  // 元数据：early2 没有 /api/meta，由国家目录 + 站点目录组装（不再请求旧接口）
  async function buildMeta() {
    var cat = await get("/api/e2/geo/catalog");
    var sitesRes = await get("/api/e2/sites");
    var countries = (cat.countries || []).map(function (c) {
      return { code: c.iso2, name: c.zh, name_en: c.en };
    });
    var provinces = (sitesRes.sites || []).map(function (s) {
      return { region_id: s.key, key: s.key, name: s.name, name_en: s.name_en,
               country: s.country, lat: s.lat, lng: s.lng, crops: s.crops || [],
               counties: [] };
    });
    return {
      countries: countries,
      provinces: provinces,
      divisions: cat.divisions || [],
      crops: [{ key: "rice" }, { key: "durian" }, { key: "coffee" }, { key: "banana" }]
    };
  }
  function applyRoleNav() {
    document.querySelectorAll("#nav a").forEach(function (a) {
      var roles = (a.dataset.roles || "").split(",");
      a.style.display = roles.indexOf(state.role || "field") >= 0 ? "" : "none";
    });
    document.querySelectorAll("#nav .nav-group").forEach(function (g) {
      var n = g.nextElementSibling, any = false;
      while (n && !n.classList.contains("nav-group")) {
        if (n.tagName === "A" && n.style.display !== "none") any = true;
        n = n.nextElementSibling;
      }
      g.style.display = any ? "" : "none";
    });
  }

  /* ---------------- 语言 ---------------- */
  function applyStaticI18n() {
    document.querySelectorAll("[data-i18n]").forEach(function (el) {
      el.textContent = t(el.getAttribute("data-i18n"));
    });
    document.querySelectorAll("[data-i18n-ph]").forEach(function (el) {
      el.setAttribute("placeholder", t(el.getAttribute("data-i18n-ph")));
    });
    document.querySelectorAll("#nav a").forEach(function (a) {
      a.textContent = t("nav_" + a.dataset.page);
    });
    document.querySelectorAll("#nav .nav-group").forEach(function (g) {
      var key = g.getAttribute("data-i18n");
      if (key) g.textContent = t(key);
    });
    var foot = document.querySelector(".login-foot");
    if (foot) foot.textContent = "东盟农卫 CropGuard | 东盟农作物病虫害识别与预警系统 | 2026";
    document.getElementById("langBtn").textContent = LANG_NAME[state.lang] || "中文";
  }
  function setLang(l) {
    if (!LANG_NAME[l]) return;
    state.lang = l; localStorage.setItem("cg_lang", l);
    document.documentElement.lang = l === "zh" ? "zh-CN" : (FALLBACK_LANGS[l] ? "en" : l);
    applyStaticI18n();
    hide("#langMenu");
    if (state.user) {
      document.getElementById("upRole").textContent = state.role === "admin" ? t("role_admin") : t("role_field");
      document.getElementById("upOrg").textContent = t("unassigned");
      route();
    }
  }

  /* ---------------- 启动 ---------------- */
  document.addEventListener("DOMContentLoaded", function () {
    document.documentElement.lang = state.lang === "zh" ? "zh-CN" : state.lang;
    document.getElementById("loginForm").addEventListener("submit", doLogin);
    document.getElementById("registerForm").addEventListener("submit", doRegister);
    // 注册：按 D3 隐藏入口，DOM 保留（后端无注册接口）
    var toReg = document.getElementById("toRegisterWrap");
    if (toReg) toReg.classList.add("hidden");
    document.getElementById("logoutBtn").onclick = logout;
    document.getElementById("refreshBtn").onclick = route;
    var envSel = document.getElementById("envSelect");
    if (envSel) {
      // early2 只有一个运行环境：切换无效，直接禁用并说明
      envSel.value = "operational";
      envSel.disabled = true;
      envSel.title = t("env_disabled_note");
      var wrap = envSel.closest(".env-wrap");
      if (wrap) wrap.title = t("env_disabled_note");
    }
    // 语言菜单：vi/th/id/ms 明确标注为英文回退
    document.querySelectorAll("#langMenu button").forEach(function (b) {
    });
    document.getElementById("menuBtn").onclick = function () { document.getElementById("rail").classList.toggle("open"); };
    document.getElementById("overlay").onclick = function () { closeDrawer(); closeModal(); };
    document.getElementById("langBtn").onclick = function (e) {
      e.stopPropagation(); toggle("#langMenu"); hide("#userMenu");
    };
    document.getElementById("userBtn").onclick = function (e) {
      e.stopPropagation(); toggle("#userMenu"); hide("#langMenu");
    };
    document.querySelectorAll("#langMenu button").forEach(function (b) {
      b.onclick = function () { setLang(b.dataset.lang); };
    });
    document.getElementById("langBtn").textContent = LANG_NAME[state.lang] || "中文";
    applyStaticI18n();
    document.addEventListener("click", function (e) {
      if (!e.target.closest(".pop-wrap")) { hide("#langMenu"); hide("#userMenu"); }
    });
    function clock() {
      var d = new Date();
      document.getElementById("clock").textContent = d.toTimeString().slice(0, 5);
    }
    clock(); setInterval(clock, 30000);
    window.addEventListener("hashchange", route);
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { closeDrawer(); closeModal(); hide("#langMenu"); hide("#userMenu"); }
    });
    ensureGeo().catch(function () { });
    if (!location.hash) location.hash = "#/diagnose";
    boot();
  });

  /* ---------------- 数据资格徽标（CRG-MIDTERM-01） ----------------
     每个数字、每个队列都必须能回答"它凭什么算业务"。
     徽标只做语义映射，不做判断：qualification/operational_status 由后端给。 */
  function qualLabel(q) {
    var v = t("qual_" + (q || "unclassified"));
    return v && v !== "qual_" + (q || "unclassified") ? v : (q || "—");
  }
  function qualBadge(w) {
    if (!w) return "";
    var q = w.qualification || "unclassified";
    return '<span class="qbadge q-' + esc(q) + '">' + esc(qualLabel(q)) + "</span>";
  }
  function riskTimeBadge(w) {
    if (!w) return "";
    var b = w.risk_time_basis || "current";
    // 只表达时间语义，不附加数据来源说明
    return '<span class="rt-badge">' + esc(t("risk_" + b) || b) + "</span>";
  }
  function sourceTypeLabel(s) {
    var v = t("src_" + (s || ""));
    return v && v !== "src_" + (s || "") ? v : (s || "—");
  }
  function stageLabel(s) {
    var v = t("stage_" + (s || ""));
    return v && v !== "stage_" + (s || "") ? v : (s || "—");
  }
  function operationalLabel(s) {
    var v = t("op_" + (s || ""));
    return v && v !== "op_" + (s || "") ? v : (s || "—");
  }
  function businessLabel(s) {
    var v = t("business_" + (s || ""));
    return v && v !== "business_" + (s || "") ? v : (s || "—");
  }
  function queueLabel(s) {
    var v = t("queue_" + (s || ""));
    return v && v !== "queue_" + (s || "") ? v : (s || "—");
  }
  function qualChips(w) {
    return qualBadge(w) + " " + riskTimeBadge(w);
  }


  /* ---------------- ECharts：统一初始化 / 销毁（设计基准 §10） ----------------
     只做生命周期与主题，不造数：option 里的数据必须来自后端接口。
     页面切换时由 route() 调 chartDisposeAll()，避免同一容器重复 init 造成内存泄漏。 */
  var _charts = {};
  function chartTheme() {
    var cs = getComputedStyle(document.documentElement);
    function v(name, fb) {
      var x = (cs.getPropertyValue(name) || "").trim();
      return x || fb;
    }
    return { ink: v("--ink", "#2b2b2b"), muted: v("--muted", "#7a7a7a"),
             line: v("--line", "#dcd7cf"), accent: v("--ochre", "#a8622d") };
  }
  function chart(el, option) {
    if (!el || !window.echarts) return null;
    if (!el.id) el.id = "cg-chart-" + Math.random().toString(36).slice(2);
    if (_charts[el.id]) { _charts[el.id].dispose(); delete _charts[el.id]; }
    var inst = window.echarts.init(el, null, { renderer: "canvas" });
    inst.setOption(option || {});
    _charts[el.id] = inst;
    return inst;
  }
  function chartDisposeAll() {
    Object.keys(_charts).forEach(function (id) {
      try { _charts[id].dispose(); } catch (e) { /* 已销毁 */ }
      delete _charts[id];
    });
  }

  window.CG = {
    state: state, t: t, api: api, get: get, post: post, put: put, patch: patch, esc: esc, pct: pct, num: num,
    envLabel: envLabel,
    dateStr: dateStr, timeStr: timeStr, relTime: relTime, compact: compact,
    confidencePct: confidencePct, batchStatusLabel: batchStatusLabel,
    levelLabel: levelLabel, typeLabel: typeLabel, statusLabel: statusLabel, scopeLabel: scopeLabel,
    taskLabel: taskLabel, diseaseName: diseaseName,
    cropLabel: cropLabel, cropName: cropName, countryName: countryName, provinceName: provinceName,
    countyName: countyName, levelColor: levelColor, stateColor: stateColor,
    toast: toast, loading: loading, errorBox: errorBox, emptyBox: emptyBox, badge: badge,
    typeBadge: typeBadge, statusBadge: statusBadge, scopeBadge: scopeBadge, sourceTag: sourceTag,
    panel: panel, metric: metric, selectField: selectField, table: table,
    barChart: barChart, lineChart: lineChart, hbars: hbars, donut: donut, horizonBand: horizonBand,
    chart: chart, chartTheme: chartTheme, chartDisposeAll: chartDisposeAll,
    stepsTimeline: stepsTimeline, ensureGeo: ensureGeo, mapShell: mapShell, bindMap: bindMap,
    go: go, route: route, alive: alive,
    openDrawer: openDrawer, closeDrawer: closeDrawer, openModal: openModal, closeModal: closeModal,
    confirmDialog: confirmDialog, setLang: setLang, logout: logout, showLogin: showLogin,
    applyStaticI18n: applyStaticI18n,
    qualBadge: qualBadge, riskTimeBadge: riskTimeBadge, qualChips: qualChips, qualLabel: qualLabel,
    sourceTypeLabel: sourceTypeLabel, stageLabel: stageLabel,
    operationalLabel: operationalLabel, businessLabel: businessLabel, queueLabel: queueLabel
  };
})();
