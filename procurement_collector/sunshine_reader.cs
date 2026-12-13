using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows.Automation;

internal sealed partial class SunshineReader
{
    private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
    private static readonly Regex Blocked = new Regex(
        @"^(?:403|405|412|429)$|HTTP (?:ERROR )?(?:403|405|412|429)\b"
        + @"|^(?:CAPTCHA|Access Denied|Forbidden|Method Not Allowed|Too Many Requests)\b"
        + @"|^(?:请.{0,8})?(?:人机验证|安全验证|验证码)"
        + @"|^(?:您的?|当前)?(?:访问过于频繁|访问频繁|访问被阻断|访问受限|拒绝访问|防护拦截|安全防护.{0,12}拦截)",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private readonly Process browser;
    private readonly Uri entry;
    private readonly CacheRequest cache;

    private SunshineReader(Process browser, Uri entry)
    {
        this.browser = browser;
        this.entry = entry;
        cache = new CacheRequest { TreeFilter = Automation.RawViewCondition, TreeScope = TreeScope.Element | TreeScope.Descendants };
        cache.Add(AutomationElement.NameProperty);
        cache.Add(AutomationElement.ClassNameProperty);
        cache.Add(AutomationElement.ControlTypeProperty);
        cache.Add(AutomationElement.IsEnabledProperty);
        cache.Add(AutomationElement.NativeWindowHandleProperty);
        cache.Add(ValuePattern.ValueProperty);
    }

    [MTAThread]
    private static int Main(string[] args)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        try
        {
            using (var browser = Process.GetProcessById(int.Parse(args[0], CultureInfo.InvariantCulture)))
            {
                try
                {
                    var reader = new SunshineReader(browser, new Uri(args[1]));
                    if (reader.entry.AbsolutePath != "/maincms-web/fullSearchingJx")
                        throw new ArgumentException("不支持此 Windows UI Automation 采集入口。");
                    new JiangxiProcurementReader(reader).Run();
                }
                finally
                {
                    if (!browser.HasExited)
                        browser.CloseMainWindow();
                }
            }
            return 0;
        }
        catch (Exception error)
        {
            Send(new { error = "Windows UI Automation 读取失败（" + error.Message + "）" });
            return 1;
        }
    }

    private static void Send(object message)
    {
        Console.WriteLine(Json.Serialize(message));
    }

    private static Condition Control(ControlType type)
    {
        return new PropertyCondition(AutomationElement.ControlTypeProperty, type);
    }

    private static string CachedValue(AutomationElement element)
    {
        return element.GetCachedPropertyValue(ValuePattern.ValueProperty, true) as string ?? "";
    }

    private static string Name(AutomationElement element)
    {
        return (element.Cached.Name ?? "").Trim();
    }

    private static bool HasClass(AutomationElement element, string name)
    {
        return (element.Cached.ClassName ?? "").Split((char[])null, StringSplitOptions.RemoveEmptyEntries).Contains(name);
    }

    private static IEnumerable<AutomationElement> Descendants(AutomationElement element)
    {
        foreach (AutomationElement child in element.CachedChildren)
        {
            yield return child;
            foreach (var descendant in Descendants(child))
                yield return descendant;
        }
    }

    private static string Text(AutomationElement element)
    {
        string name = Name(element);
        return name.Length > 0 ? name : string.Join(" ", Descendants(element)
            .Where(item => item.Cached.ControlType == ControlType.Text)
            .Select(Name).Where(value => value.Length > 0));
    }

    private bool SameOrigin(Uri address)
    {
        return address.Scheme == entry.Scheme && address.Authority == entry.Authority;
    }

    private AutomationElement WebDocument(AutomationElement window)
    {
        var descendants = Descendants(window.GetUpdatedCache(cache)).ToArray();
        var document = descendants.FirstOrDefault(IsWebDocument);
        if (document != null)
            return document;
        foreach (var element in descendants.Where(item => HasClass(item, "Chrome_RenderWidgetHostHWND")))
        {
            // Request the renderer's own UIA tree when Chrome has only exposed its
            // browser chrome through the outer window.
            int handle = element.Cached.NativeWindowHandle;
            if (handle == 0)
                continue;
            var renderer = AutomationElement.FromHandle(new IntPtr(handle)).GetUpdatedCache(cache);
            document = Descendants(renderer).FirstOrDefault(IsWebDocument);
            if (document != null)
                return document;
        }
        return null;
    }

    private static bool IsWebDocument(AutomationElement item)
    {
        return item.Cached.ControlType == ControlType.Document && (CachedValue(item).Length > 0 || Name(item).Length > 0);
    }
}
