// AniBridge 0.2: локальный TCP-сервер (127.0.0.1) внутри Studio. Протокол: docs/09_AUTONOMY.md, tools/bridge/protocol.py.
// Одна строка = один JSON. Команды выполняются в главном потоке Unity (Update), сеть читается в фоновых потоках.
// Имена методов игры взяты из отчёта probe_api (digest.md, 2026-12-03). Игровые типы вызываются через reflection.
using System;
using System.Collections;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using BepInEx;
using BepInEx.Configuration;
using UnityEngine;

namespace AniBridge
{
    [BepInPlugin(Guid, "AniBridge", Version)]
    [BepInProcess("StudioNEOV2")]
    public class AniBridgePlugin : BaseUnityPlugin
    {
        public const string Guid = "agaiani.anibridge";
        public const string Version = "0.7.0";
        public const int Protocol = 1;

        ConfigEntry<int> _port;
        ConfigEntry<bool> _direct;
        SeqState _seq = new SeqState();

        // Плавный переход между анимациями: pose_snapshot запоминает локальные повороты и позиции костей,
        // pose_blend на N шагов подмешивает запомненную позу к новой (вес растёт 0 -> 1, сглаженно).
        class PoseSnap { public Transform[] T; public Quaternion[] R; public Vector3[] P; }
        PoseSnap _snap;
        bool _blendOn;
        int _blendTotal, _blendStep;
        static readonly string[] BlendSkip = { "hair", "mune", "bust", "skirt", "acc_" };   // динамические кости и аксессуары не трогаем
        TcpListener _listener;
        volatile bool _stop;
        readonly ConcurrentQueue<Job> _jobs = new ConcurrentQueue<Job>();

        class Job
        {
            public string Line;
            public string Response;   // null после Dispatch = ответ придёт позже (корутина)
            public ManualResetEventSlim Done = new ManualResetEventSlim(false);
            public int TimeoutMs = 60000;
        }

        void Awake()
        {
            _port = Config.Bind("Server", "Port", 37201, "TCP-порт на 127.0.0.1");
            _direct = Config.Bind("Server", "DirectAccess", true,
                "Разрешить get_member / set_member / invoke (прямой доступ к объектам персонажа). Выключите, если не нужен.");
            try
            {
                _listener = new TcpListener(IPAddress.Loopback, _port.Value);
                _listener.Start();
                new Thread(AcceptLoop) { IsBackground = true, Name = "AniBridge-accept" }.Start();
                Logger.LogInfo("AniBridge " + Version + " слушает 127.0.0.1:" + _port.Value);
            }
            catch (Exception e)
            {
                Logger.LogError("AniBridge: не удалось открыть порт: " + e.Message);
            }
        }

        void OnDestroy()
        {
            _stop = true;
            try { if (_listener != null) _listener.Stop(); } catch { }
        }

        void Update()
        {
            Job j;
            int n = 0;
            while (n++ < 16 && _jobs.TryDequeue(out j))
            {
                try { j.Response = Dispatch(j); }
                catch (Exception e) { j.Response = Err(null, e.Message); }
                if (j.Response != null) j.Done.Set();
            }
        }

        void LateUpdate()
        {
            if (!_blendOn || _snap == null) return;
            if (_blendStep >= _blendTotal) { _blendOn = false; return; }
            float t = (float)_blendStep / _blendTotal;
            float w = t * t * (3f - 2f * t);
            for (int i = 0; i < _snap.T.Length; i++)
            {
                Transform tr = _snap.T[i];
                if (tr == null) continue;
                tr.localRotation = Quaternion.Slerp(_snap.R[i], tr.localRotation, w);
                tr.localPosition = Vector3.Lerp(_snap.P[i], tr.localPosition, w);
            }
        }

        // ---------- сеть (фоновые потоки) ----------
        void AcceptLoop()
        {
            while (!_stop)
            {
                TcpClient c;
                try { c = _listener.AcceptTcpClient(); } catch { break; }
                new Thread(() => Serve(c)) { IsBackground = true, Name = "AniBridge-client" }.Start();
            }
        }

        void Serve(TcpClient c)
        {
            try
            {
                using (c)
                using (var s = c.GetStream())
                using (var r = new StreamReader(s, new UTF8Encoding(false)))
                using (var w = new StreamWriter(s, new UTF8Encoding(false)) { AutoFlush = true, NewLine = "\n" })
                {
                    string line;
                    while (!_stop && (line = r.ReadLine()) != null)
                    {
                        if (line.Trim().Length == 0) continue;
                        var job = new Job { Line = line };
                        _jobs.Enqueue(job);
                        var waited = System.Diagnostics.Stopwatch.StartNew();
                        bool answered = false;
                        while (!_stop)
                        {
                            if (job.Done.Wait(500)) { answered = true; break; }
                            if (waited.ElapsedMilliseconds > job.TimeoutMs) break;
                        }
                        w.WriteLine(answered ? job.Response : Err(null, "таймаут: Studio не ответила вовремя"));
                    }
                }
            }
            catch (IOException) { }
            catch (Exception e) { Logger.LogWarning("AniBridge клиент: " + e.Message); }
        }

        // ---------- помощники ----------
        static string Err(object id, string msg)
        {
            return MiniJson.Serialize(new Dictionary<string, object> { { "id", id }, { "ok", false }, { "error", msg } });
        }

        static string Ok(object id, object result)
        {
            return MiniJson.Serialize(new Dictionary<string, object> { { "id", id }, { "ok", true }, { "result", result } });
        }

        static string S(Dictionary<string, object> d, string k)
        {
            object v;
            if (!d.TryGetValue(k, out v) || v == null) throw new Exception("нет аргумента " + k);
            return Convert.ToString(v);
        }

        static bool Has(Dictionary<string, object> d, string k)
        {
            object v;
            return d.TryGetValue(k, out v) && v != null;
        }

        static List<object> L(params object[] a) { return new List<object>(a); }

        static object Oci(Dictionary<string, object> req) { return Reflect.FindChar(Convert.ToInt32(req["char"])); }

        static object Cha(object oci) { return Reflect.GetMember(oci, null, "charInfo"); }

        static object CamCtrl() { return Reflect.GetMember(Reflect.StudioInstance(), null, "cameraCtrl"); }

        static void Try(Dictionary<string, object> d, string key, Func<object> f)
        {
            try { d[key] = Reflect.ToJsonable(f()); }
            catch (Exception e) { d[key] = "ошибка: " + e.Message; }
        }

        static Dictionary<string, object> State(object oci)
        {
            var cha = Cha(oci);
            var d = new Dictionary<string, object>();
            Try(d, "eyebrow_ptn", () => Reflect.Invoke(cha, "GetEyebrowPtn", null));
            Try(d, "eyes_ptn", () => Reflect.Invoke(cha, "GetEyesPtn", null));
            Try(d, "mouth_ptn", () => Reflect.Invoke(cha, "GetMouthPtn", null));
            Try(d, "mouth_open_max", () => Reflect.Invoke(cha, "GetMouthOpenMax", null));   // верхний предел, не текущее значение
            Try(d, "mouth_open", () => Reflect.Resolve(oci, "oiCharInfo.mouthOpen"));
            Try(d, "eyes_blink", () => Reflect.Invoke(cha, "GetEyesBlinkFlag", null));
            Try(d, "look_eyes_ptn", () => Reflect.Invoke(cha, "GetLookEyesPtn", null));
            Try(d, "look_neck_ptn", () => Reflect.Invoke(cha, "GetLookNeckPtn", null));
            d["camera"] = CamState();
            return d;
        }

        static Dictionary<string, object> CamState()
        {
            var cam = new Dictionary<string, object>();
            Try(cam, "target", () => Reflect.GetMember(CamCtrl(), null, "targetPos"));
            Try(cam, "angle", () => Reflect.GetMember(CamCtrl(), null, "cameraAngle"));
            Try(cam, "distance", () => Reflect.Resolve(CamCtrl(), "cameraData.distance"));
            Try(cam, "fov", () => Reflect.GetMember(CamCtrl(), null, "fieldOfView"));
            return cam;
        }

        // distance в cameraData может быть Vector3 (0,0,-d) или числом: смотрим по текущему значению
        static void SetDistance(object cc, double d)
        {
            object cd = Reflect.GetMember(cc, null, "cameraData");
            object cur = Reflect.GetMember(cd, null, "distance");
            if (cur is Vector3) Reflect.SetMember(cd, "distance", L(0.0, 0.0, -d));
            else Reflect.SetMember(cd, "distance", d);
        }

        // ---------- команды (главный поток) ----------
        string Dispatch(Job job)
        {
            Dictionary<string, object> req;
            try { req = MiniJson.Parse(job.Line) as Dictionary<string, object>; }
            catch (Exception e) { return Err(null, "битый JSON: " + e.Message); }
            if (req == null) return Err(null, "ожидался JSON-объект");
            object id;
            req.TryGetValue("id", out id);
            try
            {
                string cmd = S(req, "cmd");
                switch (cmd)
                {
                    case "ping":
                        return Ok(id, new Dictionary<string, object> {
                            { "plugin", "AniBridge" }, { "version", Version }, { "protocol", Protocol },
                            { "unity", Application.unityVersion }, { "direct_access", _direct.Value } });
                    case "introspect":
                    {
                        object lim; int limit = 200;
                        if (req.TryGetValue("limit", out lim) && lim != null) limit = Convert.ToInt32(lim);
                        string flt = req.ContainsKey("filter") ? Convert.ToString(req["filter"]) : null;
                        string target = S(req, "target");
                        return Ok(id, new Dictionary<string, object> { { "target", target }, { "members", Reflect.Introspect(target, flt, limit) } });
                    }
                    case "list_anims":
                    {
                        int ag = Has(req, "group") ? Convert.ToInt32(req["group"]) : -1;
                        int ac = Has(req, "category") ? Convert.ToInt32(req["category"]) : -1;
                        int al = Has(req, "limit") ? Convert.ToInt32(req["limit"]) : 5000;
                        return Ok(id, Reflect.ListAnims(ag, ac, al));
                    }
                    case "render_sequence":
                    {
                        if (_seq.Running) throw new Exception("серия уже снимается");
                        string seqDir = Path.GetFullPath(S(req, "out_dir"));
                        int seqFps = Convert.ToInt32(req["fps"]);
                        int seqCount = Convert.ToInt32(req["count"]);
                        if (seqFps < 1 || seqCount < 1) throw new Exception("fps и count должны быть положительными");
                        _seq = new SeqState { Running = true, Total = seqCount, OutDir = seqDir, T0 = Time.realtimeSinceStartup, T1 = Time.realtimeSinceStartup };
                        StartCoroutine(RenderSeqCo(_seq, req, seqDir, seqFps, seqCount));
                        return Ok(id, new Dictionary<string, object> { { "started", true }, { "count", seqCount } });
                    }
                    case "pose_snapshot":
                    {
                        Component animComp = Reflect.Resolve(Oci(req), "charAnimeCtrl.animator") as Component;
                        if (animComp == null) throw new Exception("аниматор персонажа не найден (charAnimeCtrl.animator)");
                        var allT = animComp.transform.GetComponentsInChildren<Transform>(true);
                        var keep = new List<Transform>();
                        for (int ti = 1; ti < allT.Length; ti++)          // 0: корень, его не трогаем
                        {
                            string low = allT[ti].name.ToLowerInvariant();
                            bool skip = false;
                            foreach (string token in BlendSkip) if (low.Contains(token)) { skip = true; break; }
                            if (!skip) keep.Add(allT[ti]);
                        }
                        var snap = new PoseSnap { T = keep.ToArray(), R = new Quaternion[keep.Count], P = new Vector3[keep.Count] };
                        for (int ki = 0; ki < keep.Count; ki++) { snap.R[ki] = keep[ki].localRotation; snap.P[ki] = keep[ki].localPosition; }
                        _snap = snap;
                        _blendOn = false;
                        return Ok(id, new Dictionary<string, object> { { "bones", keep.Count }, { "skipped", allT.Length - 1 - keep.Count } });
                    }
                    case "pose_blend":
                    {
                        if (_snap == null) throw new Exception("сначала pose_snapshot");
                        _blendTotal = Math.Max(1, Convert.ToInt32(req["frames"]));
                        _blendStep = 0;
                        _blendOn = true;
                        return Ok(id, true);
                    }
                    case "sequence_status":
                        return Ok(id, SeqInfo(_seq));
                    case "sequence_cancel":
                        _seq.Cancel = true;
                        return Ok(id, true);
                    case "anim_info":
                    {
                        var animDict = new Dictionary<string, object>();
                        object anim = null;
                        try { anim = Reflect.Resolve(Oci(req), "charAnimeCtrl.animator"); }
                        catch (Exception ex) { animDict["error"] = "animator: " + ex.Message; }
                        if (anim != null)
                        {
                            Try(animDict, "state", () => Reflect.Invoke(anim, "GetCurrentAnimatorStateInfo", L(0)));
                            Try(animDict, "in_transition", () => Reflect.Invoke(anim, "IsInTransition", L(0)));
                            Try(animDict, "speed", () => Reflect.GetMember(anim, null, "speed"));
                        }
                        return Ok(id, animDict);
                    }
                    case "find_types":
                    {
                        object flim; int flimit = 100;
                        if (req.TryGetValue("limit", out flim) && flim != null) flimit = Convert.ToInt32(flim);
                        return Ok(id, Reflect.FindTypes(S(req, "filter"), flimit));
                    }
                    case "introspect_path":
                    {
                        object lim; int limit = 300;
                        if (req.TryGetValue("limit", out lim) && lim != null) limit = Convert.ToInt32(lim);
                        string flt = req.ContainsKey("filter") ? Convert.ToString(req["filter"]) : null;
                        return Ok(id, Reflect.IntrospectObject(Reflect.ResolvePath(S(req, "path")), flt, limit));
                    }
                    case "list_chars":
                    {
                        var list = new List<object>();
                        foreach (var kv in Reflect.Chars())
                            list.Add(new Dictionary<string, object> { { "key", kv.Key }, { "name", Reflect.CharName(kv.Value) }, { "type", kv.Value.GetType().Name } });
                        return Ok(id, list);
                    }
                    case "chalist":
                    {
                        NeedDirect();
                        object chLim; int chalistLimit = 3000;
                        if (req.TryGetValue("limit", out chLim) && chLim != null) chalistLimit = Convert.ToInt32(chLim);
                        string chalistFilter = req.ContainsKey("filter") && req["filter"] != null ? Convert.ToString(req["filter"]) : "hair";
                        return Ok(id, Reflect.ChaList(chalistFilter, chalistLimit));
                    }
                    case "get_member":
                        NeedDirect();
                        return Ok(id, Reflect.ToJsonable(Reflect.ResolvePath(S(req, "path"))));
                    case "set_member":
                        NeedDirect();
                        Reflect.SetPath(S(req, "path"), req["value"]);
                        return Ok(id, true);
                    case "invoke":
                    {
                        NeedDirect();
                        object a; req.TryGetValue("args", out a);
                        object target = Reflect.ResolvePath(S(req, "path"));
                        return Ok(id, Reflect.ToJsonable(Reflect.Invoke(target, S(req, "method"), a as List<object>)));
                    }

                    // ----- высокоуровневые команды (имена методов из digest.md) -----
                    case "get_state":
                        return Ok(id, State(Oci(req)));
                    case "set_mouth_open":
                        Reflect.Invoke(Oci(req), "ChangeMouthOpen", L(req["value"]));
                        return Ok(id, req["value"]);
                    case "set_expression":
                    {
                        var oci = Oci(req);
                        var cha = Cha(oci);
                        if (Has(req, "eyebrow")) Reflect.Invoke(cha, "ChangeEyebrowPtn", L(req["eyebrow"], true));
                        if (Has(req, "eyes")) Reflect.Invoke(cha, "ChangeEyesPtn", L(req["eyes"], true));
                        if (Has(req, "mouth")) Reflect.Invoke(oci, "ChangeMouthPtn", L(req["mouth"]));
                        return Ok(id, State(oci));
                    }
                    case "set_blink":
                        Reflect.Invoke(Oci(req), "ChangeBlink", L(req["enabled"]));
                        return Ok(id, req["enabled"]);
                    case "set_look":
                    {
                        var oci = Oci(req);
                        if (Has(req, "eyes")) Reflect.Invoke(oci, "ChangeLookEyesPtn", L(req["eyes"], true));
                        if (Has(req, "neck")) Reflect.Invoke(oci, "ChangeLookNeckPtn", L(req["neck"]));
                        return Ok(id, State(oci));
                    }
                    case "set_anim":
                        Reflect.Invoke(Oci(req), "LoadAnime", L(req["group"], req["category"], req["no"], 0.0));
                        return Ok(id, true);
                    case "set_camera":
                    {
                        var cc = CamCtrl();
                        Reflect.SetMember(cc, "targetPos", req["target"]);
                        Reflect.SetMember(cc, "cameraAngle", req["angle"]);
                        SetDistance(cc, Convert.ToDouble(req["distance"], System.Globalization.CultureInfo.InvariantCulture));
                        if (Has(req, "fov")) Reflect.SetMember(cc, "fieldOfView", req["fov"]);
                        return Ok(id, CamState());
                    }
                    case "render_frame":
                    {
                        string path = Path.GetFullPath(S(req, "path"));
                        string engine = Has(req, "engine") ? S(req, "engine") : "screencap";
                        if (engine == "screencap")
                        {
                            // как F11 у Screenshot Manager (Composite даёт прозрачность), но с нашим путём и размером; ответ придёт из корутины
                            int sw = Has(req, "width") ? Convert.ToInt32(req["width"]) : 0;
                            int sh = Has(req, "height") ? Convert.ToInt32(req["height"]) : 0;
                            int sd = Has(req, "downscale") ? Convert.ToInt32(req["downscale"]) : 0;
                            string sa = Has(req, "alpha_mode") ? S(req, "alpha_mode") : null;
                            if (sa == null && Has(req, "alpha") && !Convert.ToBoolean(req["alpha"])) sa = "none";
                            StartCoroutine(RenderScreencapCo(job, id, path, sw, sh, sd, sa));
                            return null; // ответ отправит корутина
                        }
                        // запасной способ: байты PNG из GameScreenShot.CreatePngScreen (прозрачности не даёт)
                        int w = Has(req, "width") ? Convert.ToInt32(req["width"]) : Screen.width;
                        int h = Has(req, "height") ? Convert.ToInt32(req["height"]) : Screen.height;
                        bool argb = !Has(req, "alpha") || Convert.ToBoolean(req["alpha"]);
                        string dir = Path.GetDirectoryName(path);
                        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                        object gss = Reflect.GetMember(Reflect.StudioInstance(), null, "gameScreenShot");
                        byte[] png = Reflect.Invoke(gss, "CreatePngScreen", L(w, h, argb, false)) as byte[];
                        if (png == null || png.Length < 24) throw new Exception("CreatePngScreen вернула пустой результат");
                        File.WriteAllBytes(path, png);
                        return Ok(id, PngInfo(path, png, engine));
                    }
                    default:
                        return Err(id, "команда " + cmd + " не реализована в плагине (в протоколе status=planned); используйте invoke/set_member");
                }
            }
            catch (Exception e)
            {
                return Err(id, e.Message);
            }
        }

        static Dictionary<string, object> PngInfo(string path, byte[] head, string engine)
        {
            int pw = 0, ph = 0;
            if (head != null && head.Length >= 24)
            {
                pw = (head[16] << 24) | (head[17] << 16) | (head[18] << 8) | head[19];
                ph = (head[20] << 24) | (head[21] << 16) | (head[22] << 8) | head[23];
            }
            return new Dictionary<string, object> { { "path", path }, { "bytes", new FileInfo(path).Length }, { "width", pw }, { "height", ph }, { "engine", engine } };
        }

        class CaptureResult
        {
            public string Error;
            public byte[] Head;
            public bool WriterDone;
        }

        IEnumerator RunWriter(IEnumerator inner, CaptureResult r)
        {
            yield return StartCoroutine(inner);
            r.WriterDone = true;
        }

        // Один кадр через Screenshot Manager (как F11). Ожидание ограничено реальным временем: при timeScale=0 завис бы WaitForSeconds.
        IEnumerator CaptureCore(CaptureResult r, string path, int reqW, int reqH, int reqDown, string alphaName)
        {
            yield return new WaitForEndOfFrame();
            string error = null;
            IEnumerator writer = null;
            try
            {
                object sm = Reflect.ResolvePath("plugin:Screencap.ScreenshotManager");
                int cw = reqW > 0 ? reqW : Convert.ToInt32(Reflect.Resolve(sm, "ResolutionX.Value"));
                int ch = reqH > 0 ? reqH : Convert.ToInt32(Reflect.Resolve(sm, "ResolutionY.Value"));
                int cd = reqDown > 0 ? reqDown : Convert.ToInt32(Reflect.Resolve(sm, "DownscalingRate.Value"));
                object alpha;
                if (alphaName == null) alpha = Reflect.Resolve(sm, "CaptureAlphaMode.Value");
                else
                {
                    Type at = Reflect.FindType("Screencap.AlphaMode");
                    if (at == null) throw new Exception("тип Screencap.AlphaMode не найден");
                    alpha = Enum.Parse(at, alphaName, true);
                }
                string dir = Path.GetDirectoryName(path);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                if (File.Exists(path)) File.Delete(path);
                object rt;
                Reflect.Invoke(sm, "FirePreCapture", null);
                try { rt = Reflect.Invoke(sm, "DoCaptureRender", L(cw, ch, cd, alpha)); }
                finally { Reflect.Invoke(sm, "FirePostCapture", null); }
                writer = Reflect.Invoke(sm, "WriteTex", L(rt, alpha, path)) as IEnumerator;
                if (writer == null) error = "WriteTex не вернул корутину";
            }
            catch (Exception e) { error = e.Message; }
            if (error != null)
            {
                r.Error = error;
                yield break;
            }
            StartCoroutine(RunWriter(writer, r));
            float t0 = Time.realtimeSinceStartup;
            long last = -1;
            bool stable = false;
            while (Time.realtimeSinceStartup - t0 < 20f)
            {
                if (r.WriterDone && File.Exists(path))
                {
                    long len = new FileInfo(path).Length;
                    if (len > 0 && len == last) { stable = true; break; }
                    last = len;
                }
                yield return null;
            }
            if (!stable)
            {
                r.Error = (r.WriterDone ? "файл не появился за 20 с: " : "WriteTex не завершился за 20 с (при timeScale=0?): ") + path;
                yield break;
            }
            byte[] head = new byte[24];
            try
            {
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite)) fs.Read(head, 0, 24);
            }
            catch { }
            r.Head = head;
        }

        IEnumerator RenderScreencapCo(Job j, object id, string path, int reqW, int reqH, int reqDown, string alphaName)
        {
            var r = new CaptureResult();
            yield return StartCoroutine(CaptureCore(r, path, reqW, reqH, reqDown, alphaName));
            j.Response = r.Error != null ? Err(id, "Screencap: " + r.Error) : Ok(id, PngInfo(path, r.Head, "screencap"));
            j.Done.Set();
        }

        // Команды плана кадра (тот же JSON, что и обычные команды). Съёмка внутри плана запрещена.
        string ApplyOps(object opsObj)
        {
            var ops = opsObj as List<object>;
            if (ops == null) return null;
            foreach (object o in ops)
            {
                var d = o as Dictionary<string, object>;
                if (d == null) return "команда плана должна быть объектом";
                object c;
                if (!d.TryGetValue("cmd", out c) || c == null) return "в команде плана нет cmd";
                string cname = Convert.ToString(c);
                if (cname.StartsWith("render_")) return "в плане нельзя вызывать " + cname;
                string resp;
                try { resp = Dispatch(new Job { Line = MiniJson.Serialize(d) }); }
                catch (Exception e) { return cname + ": " + e.Message; }
                if (resp == null) return cname + ": асинхронные команды в плане не поддерживаются";
                var parsed = MiniJson.Parse(resp) as Dictionary<string, object>;
                object okv;
                if (parsed != null && parsed.TryGetValue("ok", out okv) && okv is bool && !(bool)okv)
                    return cname + ": " + Convert.ToString(parsed["error"]);
            }
            return null;
        }

        class SeqState
        {
            public bool Running, Cancel;
            public int Done, Total;
            public string Error, OutDir;
            public float T0, T1;
        }

        static Dictionary<string, object> SeqInfo(SeqState q)
        {
            float end = q.Running ? Time.realtimeSinceStartup : q.T1;
            return new Dictionary<string, object> {
                { "running", q.Running }, { "done", q.Done }, { "total", q.Total }, { "error", q.Error },
                { "out_dir", q.OutDir }, { "seconds", Math.Round(end - q.T0, 1) } };
        }

        // Серия кадров с фиксированным шагом: Time.captureFramerate = fps; на один шаг timeScale=1 (ровно 1/fps игрового времени),
        // на время съёмки и записи timeScale=0 (анимация и волосы стоят). Прогресс: sequence_status, отмена: sequence_cancel.
        IEnumerator RenderSeqCo(SeqState st, Dictionary<string, object> req, string outDir, int fps, int count)
        {
            var plan = req.ContainsKey("plan") ? req["plan"] as List<object> : null;
            int startIdx = Has(req, "start_index") ? Convert.ToInt32(req["start_index"]) : 0;
            int pre = Has(req, "preroll") ? Convert.ToInt32(req["preroll"]) : 0;
            int pad = Has(req, "pad") ? Convert.ToInt32(req["pad"]) : 5;
            int sw = Has(req, "width") ? Convert.ToInt32(req["width"]) : 0;
            int sh = Has(req, "height") ? Convert.ToInt32(req["height"]) : 0;
            int sd = Has(req, "downscale") ? Convert.ToInt32(req["downscale"]) : 0;
            string sa = Has(req, "alpha_mode") ? S(req, "alpha_mode") : null;
            if (sa == null && Has(req, "alpha") && !Convert.ToBoolean(req["alpha"])) sa = "none";
            string error = null;
            try { Directory.CreateDirectory(outDir); }
            catch (Exception e) { error = e.Message; }
            if (error != null)
            {
                st.Error = "out_dir: " + error;
                st.Running = false;
                yield break;
            }
            float savedScale = Time.timeScale;
            int savedCap = Time.captureFramerate;
            Time.captureFramerate = fps;
            try
            {
                for (int i = 0; i < pre + count; i++)
                {
                    if (st.Cancel) { error = "отменено"; break; }
                    int idx = i - pre;
                    if (idx >= 0 && plan != null && idx < plan.Count)
                    {
                        error = ApplyOps(plan[idx]);
                        if (error != null) { error = "план кадра " + idx + ": " + error; break; }
                    }
                    Time.timeScale = 1f;
                    yield return null;      // ровно один кадр игры = 1/fps секунды
                    Time.timeScale = 0f;
                    if (_blendOn) _blendStep++;
                    if (idx < 0) continue;
                    var r = new CaptureResult();
                    string file = Path.Combine(outDir, (startIdx + idx).ToString().PadLeft(pad, '0') + ".png");
                    yield return StartCoroutine(CaptureCore(r, file, sw, sh, sd, sa));
                    if (r.Error != null) { error = "кадр " + (startIdx + idx) + ": " + r.Error; break; }
                    st.Done++;
                    if (st.Done % 30 == 0) Logger.LogInfo("AniBridge: снято " + st.Done + " из " + count);
                }
            }
            finally
            {
                Time.timeScale = savedScale;
                Time.captureFramerate = savedCap;
                st.Error = error;
                st.T1 = Time.realtimeSinceStartup;
                st.Running = false;
            }
        }

        void NeedDirect()
        {
            if (!_direct.Value) throw new Exception("прямой доступ выключен в настройках плагина (DirectAccess=false)");
        }
    }
}
