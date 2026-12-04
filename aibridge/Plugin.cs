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
        public const string Version = "0.4.0";
        public const int Protocol = 1;

        ConfigEntry<int> _port;
        ConfigEntry<bool> _direct;
        TcpListener _listener;
        volatile bool _stop;
        readonly ConcurrentQueue<Job> _jobs = new ConcurrentQueue<Job>();

        class Job
        {
            public string Line;
            public string Response;   // null после Dispatch = ответ придёт позже (корутина)
            public ManualResetEventSlim Done = new ManualResetEventSlim(false);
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
                        w.WriteLine(job.Done.Wait(60000) ? job.Response : Err(null, "таймаут: Studio не ответила за 60 с"));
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

        IEnumerator RenderScreencapCo(Job j, object id, string path, int reqW, int reqH, int reqDown, string alphaName)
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
                j.Response = Err(id, "Screencap: " + error);
                j.Done.Set();
                yield break;
            }
            yield return StartCoroutine(writer);
            float t0 = Time.realtimeSinceStartup;
            long last = -1;
            while (Time.realtimeSinceStartup - t0 < 20f)
            {
                if (File.Exists(path))
                {
                    long len = new FileInfo(path).Length;
                    if (len > 0 && len == last) break;
                    last = len;
                }
                yield return null;
            }
            if (!File.Exists(path))
            {
                j.Response = Err(id, "файл не появился за 20 с: " + path);
                j.Done.Set();
                yield break;
            }
            byte[] head = new byte[24];
            try
            {
                using (var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite)) fs.Read(head, 0, 24);
            }
            catch { }
            j.Response = Ok(id, PngInfo(path, head, "screencap"));
            j.Done.Set();
        }

        void NeedDirect()
        {
            if (!_direct.Value) throw new Exception("прямой доступ выключен в настройках плагина (DirectAccess=false)");
        }
    }
}
