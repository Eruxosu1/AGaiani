// AniBridge 0.1: локальный TCP-сервер (127.0.0.1) внутри Studio. Протокол: docs/09_AUTONOMY.md, tools/bridge/protocol.py.
// Одна строка = один JSON. Все команды выполняются в главном потоке Unity (Update), сеть читается в фоновых потоках.
// СТАТУС: не собиралось и не запускалось (в среде разработки нет .NET и игры). Первая сборка: scripts\build-plugin.ps1.
using System;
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
        public const string Version = "0.1.0";
        public const int Protocol = 1;

        ConfigEntry<int> _port;
        ConfigEntry<bool> _direct;
        TcpListener _listener;
        volatile bool _stop;
        readonly ConcurrentQueue<Job> _jobs = new ConcurrentQueue<Job>();

        class Job
        {
            public string Line;
            public string Response;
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
                try { j.Response = Dispatch(j.Line); }
                catch (Exception e) { j.Response = Err(null, e.Message); }
                j.Done.Set();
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
                        w.WriteLine(job.Done.Wait(30000) ? job.Response : Err(null, "таймаут: главный поток Studio не отвечает"));
                    }
                }
            }
            catch (IOException) { }
            catch (Exception e) { Logger.LogWarning("AniBridge клиент: " + e.Message); }
        }

        // ---------- команды (главный поток) ----------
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

        string Dispatch(string line)
        {
            Dictionary<string, object> req;
            try { req = MiniJson.Parse(line) as Dictionary<string, object>; }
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
                    default:
                        return Err(id, "команда " + cmd + " ещё не реализована в плагине (в протоколе status=planned); используйте invoke/set_member");
                }
            }
            catch (Exception e)
            {
                return Err(id, e.Message);
            }
        }

        void NeedDirect()
        {
            if (!_direct.Value) throw new Exception("прямой доступ выключен в настройках плагина (DirectAccess=false)");
        }
    }
}
