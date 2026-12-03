// Agent-owned JSON-lines adapter. Loads the user's installed engine libraries;
// never starts HearthstoneDeckTracker.exe, reads its logs, or copies its DLLs.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Web.Script.Serialization;

class StandaloneCombat
{
    static string libraryDirectory;
    static Assembly buddy, hearth;
    static System.Threading.Timer parentMonitor;
    static JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 2097152, RecursionLimit = 40 };

    static object Get(object target, string name)
    {
        Type t = target as Type ?? target.GetType();
        object instance = target is Type ? null : target;
        PropertyInfo p = t.GetProperty(name);
        if(p != null) return p.GetValue(instance, null);
        FieldInfo f = t.GetField(name);
        if(f == null) throw new InvalidOperationException("Missing field: " + name);
        return f.GetValue(instance);
    }
    static object Coerce(object value, Type type)
    {
        if(value == null) return null;
        Type actual = Nullable.GetUnderlyingType(type) ?? type;
        if(actual.IsInstanceOfType(value)) return value;
        if(actual.IsEnum) return Enum.Parse(actual, Convert.ToString(value), true);
        return Convert.ChangeType(value, actual, CultureInfo.InvariantCulture);
    }
    static void Set(object target, string name, object value)
    {
        Type t = target.GetType();
        PropertyInfo p = t.GetProperty(name);
        if(p != null && p.CanWrite) { p.SetValue(target, Coerce(value, p.PropertyType), null); return; }
        FieldInfo f = t.GetField(name);
        if(f == null) throw new InvalidOperationException("Missing writable field: " + name);
        f.SetValue(target, Coerce(value, f.FieldType));
    }
    static object Call(object target, string name, params object[] args)
    {
        Type t = target as Type ?? target.GetType();
        object instance = target is Type ? null : target;
        MethodInfo[] methods = t.GetMethods().Where(m => m.Name == name && m.GetParameters().Length == args.Length).ToArray();
        foreach(MethodInfo method in methods)
        {
            ParameterInfo[] parameters = method.GetParameters();
            object[] converted = new object[args.Length];
            try { for(int i = 0; i < args.Length; i++) converted[i] = Coerce(args[i], parameters[i].ParameterType); }
            catch { continue; }
            return method.Invoke(instance, converted);
        }
        throw new InvalidOperationException("No supported method: " + name);
    }
    static Dictionary<string, object> Obj(object value) { return (Dictionary<string, object>)value; }
    static object V(Dictionary<string,object> value, string key, object fallback)
    { object found; return value.TryGetValue(key, out found) ? found : fallback; }
    static int Num(Dictionary<string,object> value, string key, int fallback)
    { return Convert.ToInt32(V(value, key, fallback), CultureInfo.InvariantCulture); }
    static IEnumerable<object> ArrayOf(object value) { return (value as IEnumerable ?? new object[0]).Cast<object>(); }
    static object Make(string name, params object[] args) { return Activator.CreateInstance(buddy.GetType(name, true), args); }
    static bool Has(object target, string name)
    { return target.GetType().GetProperty(name) != null || target.GetType().GetField(name) != null; }

    static object Metadata()
    {
        Type cards = hearth.GetType("HearthDb.Cards", true);
        string build = Convert.ToString(Get(cards, "Build"));
        return new { ok=true, engine="Bob's Buddy (local library)", engine_version=buddy.GetName().Version.ToString(),
                     game_version=hearth.GetName().Version.ToString(), card_build=build, standalone=true };
    }

    static object MakeMinion(Dictionary<string,object> value, object simulator, bool friendly, List<string> missing)
    {
        string id = Convert.ToString(value["id"]);
        Type util = buddy.GetType("BobsBuddy.HearthdbUtil", true);
        object definition = Call(util, "CardFromCardID", id);
        if(definition == null) throw new InvalidOperationException("Unknown card ID: " + id);
        object factory = Get(simulator, "MinionFactory");
        bool golden = Convert.ToBoolean(V(value, "golden", false));
        if(golden) {
            object premium = Call(factory, "TryGetPremiumIdFromNormal", id);
            if(premium != null && Convert.ToString(premium).Length>0) id=Convert.ToString(premium);
        }
        object minion = Call(factory, "CreateFromCardId", id, friendly);
        if(minion == null || minion.GetType().Name.IndexOf("Unknown", StringComparison.OrdinalIgnoreCase) >= 0)
            throw new InvalidOperationException("Unsupported minion: " + id);
        Set(minion, "baseAttack", Num(value, "atk", 0));
        Set(minion, "baseHealth", Num(value, "hp", 1));
        Set(minion, "golden", golden);
        Set(minion, "game_id", Num(value, "entity_id", 0));
        var keywords = new HashSet<string>(ArrayOf(V(value, "keywords", new object[0])).Select(x => Convert.ToString(x)));
        var map = new Dictionary<string,string> { {"TAUNT","taunt"}, {"DIVINE_SHIELD","hasDiv"},
            {"REBORN","reborn"}, {"WINDFURY","windfury"}, {"VENOMOUS","venomous"},
            {"POISONOUS","poisonous"}, {"STEALTH","stealth"}, {"CANT_ATTACK","cannotAttack"},
            {"BACON_RESILIENT","resilient"} };
        foreach(var field in map)
        {
            if(field.Value == "hasDiv") Set(minion, "div", keywords.Contains(field.Key) ? 1 : 0);
            else if(Has(minion, field.Value)) Set(minion, field.Value, keywords.Contains(field.Key));
            else if(keywords.Contains(field.Key)) throw new InvalidOperationException("Unsupported keyword: " + field.Key);
        }
        object countersObj;
        if(value.TryGetValue("log_counters", out countersObj))
            foreach(var counter in Obj(countersObj))
            {
                string field = counter.Key.Replace("SCRIPT_DATA_NUM_", "ScriptDataNum");
                if(Has(minion, field)) Set(minion, field, Convert.ToInt32(counter.Value, CultureInfo.InvariantCulture));
            }
        foreach(object enchObj in ArrayOf(V(value, "enchantments", new object[0])))
        {
            string card = Convert.ToString(Obj(enchObj)["id"]);
            Call(minion, "TryAttachEnchantment", card);
        }
        // The factory retains card-defined triggers and deathrattles.
        if(minion.GetType() == buddy.GetType("BobsBuddy.Minion") &&
           Convert.ToString(Get(definition, "Text")).Length > 0)
            missing.Add("Card-specific effects not verified: " + id);
        return minion;
    }

    static void SetPlayer(object player, Dictionary<string,object> data, object simulator, bool friendly, List<string> missing)
    {
        Set(player, "Tier", Num(data, "tier", 1));
        Set(player, "Health", Num(data, "health", 40));
        IList side = (IList)Get(player, "Side");
        side.Clear();
        foreach(object value in ArrayOf(V(data, "board", new object[0]))) side.Add(MakeMinion(Obj(value), simulator, friendly, missing));
        object counters;
        if(data.TryGetValue("counters", out counters))
            foreach(var pair in Obj(counters))
            {
                if(Has(player, pair.Key)) Set(player, pair.Key, pair.Value);
                else missing.Add("Unsupported player counter: " + pair.Key);
            }
        foreach(object item in ArrayOf(V(data, "hero_powers", new object[0])))
        {
            var power = Obj(item);
            Call(player, "AddHeroPower", Convert.ToString(power["id"]), friendly,
                 Convert.ToBoolean(V(power, "activated", false)), Num(power, "data", 0), Num(power, "data2", 0),
                 Num(power, "data3", 0), null, Num(power, "entity_id", 0), false);
        }
    }

    static object Simulate(Dictionary<string,object> payload)
    {
        Stopwatch timer = Stopwatch.StartNew();
        var warnings = new List<string>();
        object simulator = Make("BobsBuddy.Simulation.Simulator");
        object input = Make("BobsBuddy.Simulation.Input");
        int turn = Num(payload, "turn", 1);
        Set(input, "turn", turn);
        Set(input, "DamageCap", Num(payload, "damage_cap", 15));
        Type raceType = hearth.GetType("HearthDb.Enums.Race", true);
        IList races = (IList)Get(input, "availableRaces");
        races.Clear();
        foreach(object race in ArrayOf(V(payload, "available_races", new object[0]))) races.Add(Enum.Parse(raceType, Convert.ToString(race), true));
        var own = Obj(payload["player"]); var other = Obj(payload["opponent"]);
        Call(Get(simulator, "MinionFactory"), "InitializeMinionPools", races, Num(own,"tier",1), Num(other,"tier",1), null, turn, false);
        SetPlayer(Get(input, "Player"), own, simulator, true, warnings);
        SetPlayer(Get(input, "Opponent"), other, simulator, false, warnings);
        int iterations = Math.Max(100, Math.Min(10000, Num(payload,"iterations",2000)));
        int budget = Math.Max(100, Math.Min(3000, Num(payload,"budget_ms",800)));
        object output = Call(simulator, "SimulateForInput", input, iterations, budget);
        Call(output, "PullStatsFromResult");
        double win=Convert.ToDouble(Get(output,"winRate")), tie=Convert.ToDouble(Get(output,"tieRate")), loss=Convert.ToDouble(Get(output,"lossRate"));
        int count=Convert.ToInt32(Get(output,"simulationCount"));
        if(count==0) count=((IList)Get(output,"damageResults")).Count;
        if(count < 1 || Double.IsNaN(win+tie+loss) || Math.Abs(win+tie+loss-1)>0.01)
            throw new InvalidOperationException("No valid completed simulations: count="+count+", rates="+win+","+tie+","+loss+", exit="+Get(output,"myExitCondition"));
        return new { ok=true, engine="Bob's Buddy (local library)", engine_version=buddy.GetName().Version.ToString(),
                     game_version=hearth.GetName().Version.ToString(), card_build=Get(hearth.GetType("HearthDb.Cards",true),"Build"),
                     win=Math.Round(win*100,1), tie=Math.Round(tie*100,1), loss=Math.Round(loss*100,1),
                     iterations=count, duration_ms=timer.ElapsedMilliseconds,
                     mean_damage=Get(output,"avDamage"), exit_condition=Get(output,"myExitCondition").ToString(),
                     warnings=warnings.Distinct().ToArray(), standalone=true };
    }

    static int Main(string[] args)
    {
        Console.InputEncoding = new UTF8Encoding(false); Console.OutputEncoding = new UTF8Encoding(false);
        try
        {
            if(args.Length < 1 || args.Length > 2 || !Directory.Exists(args[0])) throw new InvalidOperationException("Missing engine directory");
            if(args.Length == 2) {
                int parentId = Int32.Parse(args[1]);
                parentMonitor = new System.Threading.Timer(delegate(object state) {
                    try { if(Process.GetProcessById(parentId).HasExited) Environment.Exit(0); }
                    catch { Environment.Exit(0); }
                }, null, 1000, 1000);
            }
            libraryDirectory = Path.GetFullPath(args[0]);
            AppDomain.CurrentDomain.AssemblyResolve += delegate(object sender, ResolveEventArgs ev) {
                string name = new AssemblyName(ev.Name).Name;
                if(name.IndexOfAny(Path.GetInvalidFileNameChars())>=0) return null;
                string file = Path.Combine(libraryDirectory, name+".dll");
                return File.Exists(file) ? Assembly.LoadFrom(file) : null;
            };
            hearth = Assembly.LoadFrom(Path.Combine(libraryDirectory,"HearthDb.dll"));
            buddy = Assembly.LoadFrom(Path.Combine(libraryDirectory,"BobsBuddy.dll"));
            string line;
            while((line=Console.ReadLine()) != null)
            {
                object requestId=null;
                try
                {
                    if(line.Length > 1048576) throw new InvalidOperationException("Input too large");
                    var request = json.Deserialize<Dictionary<string,object>>(line);
                    requestId=V(request,"request_id",null);
                    string command = Convert.ToString(V(request,"command","simulate"));
                    if(command != "probe" && command != "simulate") throw new InvalidOperationException("Unsupported command");
                    object result = command == "probe" ? Metadata() : Simulate(request);
                    Console.WriteLine(json.Serialize(new {request_id=requestId,result=result}));
                }
                catch(Exception error)
                {
                    while(error is TargetInvocationException && error.InnerException != null) error=error.InnerException;
                    Console.WriteLine(json.Serialize(new { request_id=requestId, result=new {ok=false,error=error.GetType().Name,
                        detail=error.Message.Length > 240 ? error.Message.Substring(0,240) : error.Message} }));
                }
            }
            return 0;
        }
        catch(Exception error) { Console.Error.WriteLine(error.GetType().Name); return 1; }
    }
}
