// Доступ к объектам игры через отражение: плагин компилируется без ссылки на Assembly-CSharp
// и не ломается от версии игры. Все вызовы идут только из главного потока Unity (см. Plugin.Update).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Text.RegularExpressions;
using UnityEngine;

namespace AniBridge
{
    public static class Reflect
    {
        const BindingFlags All = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static;

        public static Type FindType(string name)
        {
            foreach (var a in AppDomain.CurrentDomain.GetAssemblies())
            {
                Type t = null;
                try { t = a.GetType(name, false); } catch { }
                if (t != null) return t;
            }
            foreach (var a in AppDomain.CurrentDomain.GetAssemblies())
            {
                Type[] types;
                try { types = a.GetTypes(); }
                catch (ReflectionTypeLoadException e) { types = e.Types.Where(x => x != null).ToArray(); }
                catch { continue; }
                foreach (var t in types) if (t.Name == name) return t;
            }
            return null;
        }

        public static List<object> Introspect(string target, string filter, int limit)
        {
            var t = FindType(target);
            if (t == null) throw new Exception("тип не найден: " + target);
            var res = new List<object>();
            foreach (var m in t.GetMembers(All).OrderBy(x => x.Name))
            {
                if (filter != null && m.Name.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                string kind, sig;
                var mi = m as MethodInfo;
                var fi = m as FieldInfo;
                var pi = m as PropertyInfo;
                if (mi != null)
                {
                    if (mi.IsSpecialName) continue; // get_/set_ показываем через свойства
                    kind = "method";
                    sig = mi.ReturnType.Name + " (" + string.Join(", ", mi.GetParameters().Select(p => p.ParameterType.Name + " " + p.Name).ToArray()) + ")";
                }
                else if (fi != null) { kind = "field"; sig = fi.FieldType.Name; }
                else if (pi != null) { kind = "property"; sig = pi.PropertyType.Name + (pi.CanWrite ? " get/set" : " get"); }
                else continue;
                res.Add(new Dictionary<string, object> {
                    { "kind", kind }, { "name", m.Name }, { "sig", sig }, { "declaring", m.DeclaringType != null ? m.DeclaringType.Name : null } });
                if (res.Count >= limit) break;
            }
            return res;
        }

        /// Члены реального (runtime) типа объекта вместе с базовыми классами, включая private; до типов UnityEngine.
        public static Dictionary<string, object> IntrospectObject(object obj, string filter, int limit)
        {
            var res = new List<object>();
            for (var t = obj.GetType(); t != null && res.Count < limit; t = t.BaseType)
            {
                if (t == typeof(object) || (t.Namespace != null && t.Namespace.StartsWith("UnityEngine"))) break;
                foreach (var m in t.GetMembers(All | BindingFlags.DeclaredOnly).OrderBy(x => x.Name))
                {
                    if (filter != null && m.Name.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    string kind, sig;
                    var mi = m as MethodInfo;
                    var fi = m as FieldInfo;
                    var pi = m as PropertyInfo;
                    if (mi != null)
                    {
                        if (mi.IsSpecialName) continue;
                        kind = "method";
                        sig = mi.ReturnType.Name + " (" + string.Join(", ", mi.GetParameters().Select(p => p.ParameterType.Name + " " + p.Name).ToArray()) + ")";
                    }
                    else if (fi != null) { kind = "field"; sig = fi.FieldType.Name; }
                    else if (pi != null) { kind = "property"; sig = pi.PropertyType.Name + (pi.CanWrite ? " get/set" : " get"); }
                    else continue;
                    res.Add(new Dictionary<string, object> { { "kind", kind }, { "name", m.Name }, { "sig", sig }, { "declaring", t.Name } });
                    if (res.Count >= limit) break;
                }
            }
            return new Dictionary<string, object> { { "type", obj.GetType().FullName }, { "members", res } };
        }

        // ----- объекты Studio -----
        public static object StudioObjects()
        {
            var st = FindType("Studio.Studio");
            if (st == null) throw new Exception("Studio.Studio не найден: плагин запущен не в StudioNEOV2?");
            object inst = GetMember(null, st, "Instance");
            if (inst == null) throw new Exception("Studio.Studio.Instance пока null (сцена не загружена)");
            return GetMember(inst, null, "dicObjectCtrl");
        }

        public static object StudioInstance()
        {
            var st = FindType("Studio.Studio");
            if (st == null) throw new Exception("Studio.Studio не найден: плагин запущен не в StudioNEOV2?");
            object inst = GetMember(null, st, "Instance");
            if (inst == null) throw new Exception("Studio.Studio.Instance пока null");
            return inst;
        }

        public static object FindChar(int key)
        {
            foreach (var kv in Chars()) if (kv.Key == key) return kv.Value;
            throw new Exception("нет персонажа с ключом " + key);
        }

        public static List<KeyValuePair<int, object>> Chars()
        {
            var res = new List<KeyValuePair<int, object>>();
            var dic = StudioObjects() as IDictionary;
            if (dic == null) throw new Exception("dicObjectCtrl не словарь");
            foreach (DictionaryEntry e in dic)
                if (e.Value != null && IsOciChar(e.Value)) res.Add(new KeyValuePair<int, object>(Convert.ToInt32(e.Key), e.Value));
            return res;
        }

        // реальные типы: OCICharFemale / OCICharMale, наследники OCIChar
        static bool IsOciChar(object o)
        {
            for (var t = o.GetType(); t != null; t = t.BaseType) if (t.Name == "OCIChar") return true;
            return false;
        }

        public static string CharName(object oci)
        {
            try { return Convert.ToString(Resolve(oci, "treeNodeObject.textName")); } catch { return null; }
        }

        /// path: "char:<ключ>" (OCIChar) или "chactrl:<ключ>" (ChaControl = OCIChar.charInfo), далее .члены.
        /// Каталог анимаций Studio: Studio.Info.Instance.dicAnimeLoadInfo (группа -> категория -> номер -> AnimeLoadInfo).
        public static List<object> ListAnims(int onlyGroup, int onlyCategory, int limit)
        {
            var res = new List<object>();
            Type infoType = FindType("Studio.Info");
            if (infoType == null) throw new Exception("тип Studio.Info не найден");
            object inst = GetMember(null, infoType, "Instance");
            var groups = GetMember(inst, null, "dicAnimeLoadInfo") as IDictionary;
            if (groups == null) throw new Exception("dicAnimeLoadInfo не словарь");
            foreach (DictionaryEntry g in groups)
            {
                int gk = Convert.ToInt32(g.Key);
                if (onlyGroup >= 0 && gk != onlyGroup) continue;
                var cats = g.Value as IDictionary;
                if (cats == null) continue;
                foreach (DictionaryEntry c in cats)
                {
                    int ck = Convert.ToInt32(c.Key);
                    if (onlyCategory >= 0 && ck != onlyCategory) continue;
                    var items = c.Value as IDictionary;
                    if (items == null) continue;
                    foreach (DictionaryEntry n in items)
                    {
                        string nm = null;
                        try { nm = Convert.ToString(GetMember(n.Value, null, "name")); } catch { }
                        res.Add(new Dictionary<string, object> { { "group", gk }, { "category", ck }, { "no", Convert.ToInt32(n.Key) }, { "name", nm } });
                        if (res.Count >= limit) return res;
                    }
                }
            }
            return res;
        }

        public static List<object> FindTypes(string filter, int limit)
        {
            var res = new List<object>();
            foreach (var a in AppDomain.CurrentDomain.GetAssemblies())
            {
                Type[] types;
                try { types = a.GetTypes(); }
                catch (ReflectionTypeLoadException e) { types = e.Types.Where(x => x != null).ToArray(); }
                catch { continue; }
                foreach (var t in types)
                {
                    if (t.FullName == null || t.FullName.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    res.Add(new Dictionary<string, object> { { "name", t.FullName }, { "assembly", a.GetName().Name } });
                    if (res.Count >= limit) return res;
                }
            }
            return res;
        }

        public static object ResolvePath(string path)
        {
            // plugin:<Тип>[|член.путь] - экземпляр плагина/компонента в сцене; static:<Тип>|член.путь - статический член
            if (path.StartsWith("plugin:") || path.StartsWith("static:"))
            {
                bool isPlugin = path.StartsWith("plugin:");
                string pSpec = path.Substring(7);
                int pBar = pSpec.IndexOf('|');
                string pTypeName = pBar < 0 ? pSpec : pSpec.Substring(0, pBar);
                string pTail = pBar < 0 ? "" : pSpec.Substring(pBar + 1);
                Type pType = FindType(pTypeName);
                if (pType == null) throw new Exception("тип не найден: " + pTypeName);
                if (isPlugin)
                {
                    object pInst = UnityEngine.Object.FindObjectOfType(pType);
                    if (pInst == null) throw new Exception("экземпляр не найден в сцене: " + pTypeName);
                    return pTail.Length > 0 ? Resolve(pInst, pTail) : pInst;
                }
                if (pTail.Length == 0) throw new Exception("для static: укажите член после |");
                string pFirst = pTail.Split('.')[0];
                object pCur = GetMember(null, pType, pFirst);
                string pMore = pTail.Length > pFirst.Length ? pTail.Substring(pFirst.Length + 1) : "";
                return pMore.Length > 0 ? Resolve(pCur, pMore) : pCur;
            }
            if (path.StartsWith("studio:"))
            {
                string studioRest = path.Substring(7);
                object st = StudioInstance();
                return studioRest.Length > 0 ? Resolve(st, studioRest) : st;
            }
            var m = Regex.Match(path, @"^(char|chactrl):(\d+)((?:\..+)?)$");
            if (!m.Success) throw new Exception("путь должен начинаться с char:<ключ> или chactrl:<ключ>");
            int key = int.Parse(m.Groups[2].Value);
            object oci = null;
            foreach (var kv in Chars()) if (kv.Key == key) oci = kv.Value;
            if (oci == null) throw new Exception("нет персонажа с ключом " + key);
            object cur = oci;
            if (m.Groups[1].Value == "chactrl") cur = GetMember(oci, null, "charInfo");
            string rest = m.Groups[3].Value;
            return rest.Length > 1 ? Resolve(cur, rest.Substring(1)) : cur;
        }

        public static object Resolve(object obj, string dotted)
        {
            object cur = obj;
            foreach (var part in dotted.Split('.'))
            {
                if (cur == null) throw new Exception("null на пути перед " + part);
                var im = Regex.Match(part, @"^(\w+)\[(\d+)\]$");
                if (im.Success)
                {
                    cur = GetMember(cur, null, im.Groups[1].Value);
                    var list = cur as IList;
                    if (list == null) throw new Exception(im.Groups[1].Value + " не список");
                    cur = list[int.Parse(im.Groups[2].Value)];
                }
                else cur = GetMember(cur, null, part);
            }
            return cur;
        }

        public static object GetMember(object obj, Type staticType, string name)
        {
            var t = obj != null ? obj.GetType() : staticType;
            for (var tt = t; tt != null; tt = tt.BaseType)
            {
                var f = tt.GetField(name, All | BindingFlags.DeclaredOnly);
                if (f != null) return f.GetValue(f.IsStatic ? null : obj);
                var p = tt.GetProperty(name, All | BindingFlags.DeclaredOnly);
                if (p != null && p.GetIndexParameters().Length == 0) return p.GetValue(obj != null && !p.GetGetMethod(true).IsStatic ? obj : null, null);
            }
            throw new Exception("нет члена " + name + " у " + t.Name);
        }

        public static void SetMember(object obj, string name, object value)
        {
            for (var tt = obj.GetType(); tt != null; tt = tt.BaseType)
            {
                var f = tt.GetField(name, All | BindingFlags.DeclaredOnly);
                if (f != null) { f.SetValue(f.IsStatic ? null : obj, Conv(value, f.FieldType)); return; }
                var p = tt.GetProperty(name, All | BindingFlags.DeclaredOnly);
                if (p != null && p.CanWrite) { p.SetValue(obj, Conv(value, p.PropertyType), null); return; }
            }
            throw new Exception("нет записываемого члена " + name + " у " + obj.GetType().Name);
        }

        public static void SetPath(string path, object value)
        {
            int bar = path.IndexOf('|');
            if (bar >= 0)
            {
                string after = path.Substring(bar + 1);
                int d2 = after.LastIndexOf('.');
                string ownerPath = d2 < 0 ? path.Substring(0, bar) : path.Substring(0, bar + 1 + d2);
                SetMember(ResolvePath(ownerPath), d2 < 0 ? after : after.Substring(d2 + 1), value);
                return;
            }
            int dot = path.LastIndexOf('.');
            if (dot < 0 || path.IndexOf(':') > dot) throw new Exception("для записи нужен путь до члена, например chactrl:0.имя");
            object owner = ResolvePath(path.Substring(0, dot));
            SetMember(owner, path.Substring(dot + 1), value);
        }

        public static object Invoke(object obj, string method, IList<object> args)
        {
            args = args ?? new List<object>();
            Exception last = null;
            for (var tt = obj.GetType(); tt != null; tt = tt.BaseType)
            {
                foreach (var m in tt.GetMethods(All | BindingFlags.DeclaredOnly))
                {
                    if (m.Name != method) continue;
                    var ps = m.GetParameters();
                    if (ps.Length < args.Count || ps.Skip(args.Count).Any(p => !p.IsOptional)) continue;
                    try
                    {
                        var call = new object[ps.Length];
                        for (int i = 0; i < ps.Length; i++)
                            call[i] = i < args.Count ? Conv(args[i], ps[i].ParameterType) : ps[i].DefaultValue;
                        return m.Invoke(m.IsStatic ? null : obj, call);
                    }
                    catch (Exception e) { last = e is TargetInvocationException && e.InnerException != null ? e.InnerException : e; }
                }
            }
            throw new Exception(last != null ? "вызов " + method + " не удался: " + last.Message : "нет метода " + method + " с " + args.Count + " арг.");
        }

        public static object Conv(object v, Type t)
        {
            if (v == null) return null;
            if (t == typeof(Vector3))
            {
                var l = v as IList;
                if (l != null && l.Count == 3)
                    return new Vector3(Convert.ToSingle(l[0], System.Globalization.CultureInfo.InvariantCulture),
                                       Convert.ToSingle(l[1], System.Globalization.CultureInfo.InvariantCulture),
                                       Convert.ToSingle(l[2], System.Globalization.CultureInfo.InvariantCulture));
                throw new Exception("Vector3 ожидается как список из 3 чисел");
            }
            if (t.IsInstanceOfType(v)) return v;
            if (t.IsEnum) return v is string ? Enum.Parse(t, (string)v, true) : Enum.ToObject(t, Convert.ToInt64(v));
            var u = Nullable.GetUnderlyingType(t);
            if (u != null) return Conv(v, u);
            return Convert.ChangeType(v, t, System.Globalization.CultureInfo.InvariantCulture);
        }

        /// Ресурсы игры по категориям из ChaListControl (причёски, одежда...): [{category, category_no, id, name, info}].
        /// filter: часть имени категории (hair, top, ...). Словари ResolvePath не умеет, поэтому перебор здесь.
        public static object ChaList(string filter, int limit)
        {
            object ctrl = ResolvePath("static:Manager.Character|Instance.chaListCtrl");
            if (ctrl == null) throw new Exception("chaListCtrl не найден (Manager.Character.Instance.chaListCtrl)");
            Type catType = FindType("AIChara.ChaListDefine+CategoryNo");
            if (catType == null) throw new Exception("тип AIChara.ChaListDefine+CategoryNo не найден");
            var result = new List<object>();
            foreach (string catName in Enum.GetNames(catType))
            {
                if (!string.IsNullOrEmpty(filter) && catName.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                IDictionary dict = null;
                try { dict = Invoke(ctrl, "GetCategoryInfo", new List<object> { catName }) as IDictionary; } catch { }
                if (dict == null) continue;
                int catNo = Convert.ToInt32(Enum.Parse(catType, catName));
                foreach (DictionaryEntry entry in dict)
                {
                    if (result.Count >= limit) return result;
                    var row = new Dictionary<string, object> { { "category", catName }, { "category_no", catNo }, { "id", Convert.ToInt32(entry.Key) } };
                    object val = entry.Value;
                    if (val != null)
                    {
                        try { row["name"] = Convert.ToString(Invoke(val, "GetInfo", new List<object> { "Name" })); } catch { }
                        var info = new Dictionary<string, object>();
                        foreach (var fi in val.GetType().GetFields(BindingFlags.Public | BindingFlags.Instance))
                            if (fi.FieldType.IsPrimitive || fi.FieldType == typeof(string)) { try { info[fi.Name] = fi.GetValue(val); } catch { } }
                        row["info"] = info;
                    }
                    result.Add(row);
                }
            }
            return result;
        }

        /// Результат -> то, что умеет сериализовать MiniJson (без циклов и гигантов).
        public static object ToJsonable(object o, int depth = 0)
        {
            if (o == null || o is bool || o is string || o is int || o is long || o is double || o is float || o is short || o is byte) return o;
            if (o.GetType().IsEnum) return o.ToString();
            if (o is Vector3) { var v3 = (Vector3)o; return new List<object> { (double)v3.x, (double)v3.y, (double)v3.z }; }
            var ot = o.GetType();
            if (depth < 2 && ot.IsValueType && !ot.IsPrimitive && ot.Namespace != null && ot.Namespace.StartsWith("UnityEngine"))
            {
                var fields = new Dictionary<string, object>();
                foreach (var pi in ot.GetProperties(BindingFlags.Public | BindingFlags.Instance))
                {
                    if (!pi.CanRead || pi.GetIndexParameters().Length != 0) continue;
                    var pt = pi.PropertyType;
                    if (!(pt.IsPrimitive || pt == typeof(string) || pt.IsEnum)) continue;
                    try { fields[pi.Name] = ToJsonable(pi.GetValue(o, null), depth + 1); } catch { }
                }
                if (fields.Count > 0) return fields;
            }
            if (depth < 2 && !(o is IDictionary))
            {
                var en = o as IEnumerable;
                if (en != null) return en.Cast<object>().Take(200).Select(x => ToJsonable(x, depth + 1)).ToList();
            }
            return new Dictionary<string, object> { { "type", o.GetType().Name }, { "str", o.ToString() } };
        }
    }
}
