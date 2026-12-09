using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web;
using System.Web.Script.Serialization;
using System.Windows.Automation;

// The window lookup, hyperlink values and paging invocation come from the
// jdzy reader in the previous collector's chrome_handoff.cs.
internal sealed partial class SunshineReader
{
    private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
    private static readonly Regex Count = new Regex(@"^([0-9][0-9,]*)\s*个相关结果");
    private static readonly Regex DateLabel = new Regex(@"^发布日期\s*[:：]?\s*(.*)");
    private static readonly Regex Day = new Regex(@"^\d{4}-\d{2}-\d{2}(?:\s|$)");
    private static readonly Regex TypeLabel = new Regex(@"^(?:采购|变更|结果|候选|澄清|终止|中标|成交|废标)(?:公告|公示)?$|^采购意向$");
    private static readonly Regex Blocked = new Regex(
        @"^(?:403|405|412|429)$|HTTP (?:ERROR )?(?:403|405|412|429)\b"
        + @"|^(?:CAPTCHA|Access Denied|Forbidden|Method Not Allowed|Too Many Requests)\b"
        + @"|^(?:请.{0,8})?(?:人机验证|安全验证|验证码)"
        + @"|^(?:您的?|当前)?(?:访问过于频繁|访问频繁|访问被阻断|访问受限|拒绝访问|防护拦截|安全防护.{0,12}拦截)",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private readonly Process browser;
    private readonly Uri entry;
    private readonly string releaseTime;
    private readonly CacheRequest cache;
    private AutomationElement next;
    private string nextError;
    private int loadedPage;
    private int loadedAddressPage;
    private bool focusedTab;
    private bool advancedWithButton;

    private SunshineReader(Process browser, Uri entry)
    {
        this.browser = browser;
        this.entry = entry;
        releaseTime = HttpUtility.ParseQueryString(entry.Query)["releaseTime"];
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
                    if (reader.entry.AbsolutePath == "/maincms-web/fullSearchingJx")
                        new JiangxiProcurementReader(reader).Run();
                    else
                        reader.Run();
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

    private void Run()
    {
        string command;
        while ((command = Console.ReadLine()) != null)
        {
            var parts = command.Split(' ');
            int number;
            if (parts.Length != 2 || !int.TryParse(parts[1], out number) || number < 1
                || (parts[0] != "read" && parts[0] != "next"))
            {
                Send(new { error = "Windows UI Automation 读取组件收到无效的分页命令。" });
                return;
            }
            browser.Refresh();
            if (browser.HasExited || (loadedPage > 0 && browser.MainWindowHandle == IntPtr.Zero))
            {
                Send(new { error = "公告列表尚未读完，采集窗口已关闭。" });
                return;
            }
            if (parts[0] == "next")
                Send(Advance(number));
            else
            {
                try { Send(ReadPage(number)); }
                catch (ElementNotAvailableException) { Send(new { waiting = "浏览器正在更新公告列表" }); }
            }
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

    private static string Value(AutomationElement element)
    {
        object pattern;
        return element.TryGetCurrentPattern(ValuePattern.Pattern, out pattern) ? ((ValuePattern)pattern).Current.Value : "";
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
        return address.Scheme == entry.Scheme && (address.Authority == entry.Authority
            || (entry.Authority == "www.jdzygcg.com" && address.Authority == "jdzygcg.com"));
    }

    private int PageNumber(Uri address)
    {
        if (!SameOrigin(address) || address.AbsolutePath != entry.AbsolutePath)
            return 0;
        var query = HttpUtility.ParseQueryString(address.Query);
        if (query["releaseTime"] != releaseTime)
            return 0;
        int number;
        return int.TryParse(query["page"] ?? "1", out number) ? number : 0;
    }

    private int VisiblePageNumber(AutomationElement window)
    {
        foreach (AutomationElement edit in window.FindAll(TreeScope.Descendants, Control(ControlType.Edit)))
        {
            string value = Value(edit);
            Uri address;
            // Chrome removes the scheme from the visible address for https pages.
            if (Uri.TryCreate(value.Contains("://") ? value : entry.Scheme + "://" + value, UriKind.Absolute, out address))
            {
                int number = PageNumber(address);
                if (number > 0)
                    return number;
            }
        }
        return 0;
    }

    private bool IsDetail(string value)
    {
        Uri address;
        return Uri.TryCreate(entry, value, out address) && SameOrigin(address)
            && Regex.IsMatch(address.AbsolutePath, @"^/notice/\d+/?$");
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

    private object ReadPage(int number)
    {
        var handle = browser.MainWindowHandle;
        if (handle == IntPtr.Zero)
            return new { waiting = "采集窗口尚未打开" };
        var window = AutomationElement.FromHandle(handle);
        if (window.Current.ProcessId != browser.Id)
            return new { error = "无法确认本次启动的采集窗口。" };
        var document = WebDocument(window);
        if (document == null)
        {
            if (!focusedTab)
            {
                foreach (AutomationElement tab in window.FindAll(TreeScope.Descendants, Control(ControlType.TabItem)))
                {
                    object pattern;
                    if (tab.TryGetCurrentPattern(SelectionItemPattern.Pattern, out pattern)
                        && ((SelectionItemPattern)pattern).Current.IsSelected)
                    {
                        tab.SetFocus();
                        focusedTab = true;
                        break;
                    }
                }
            }
            return new { waiting = "采集窗口尚未加载网页" };
        }

        var nodes = Descendants(document).ToArray();
        var lines = nodes.Where(item => item.Cached.ControlType == ControlType.Text).Select(Name).ToArray();
        string restriction = new[] { Name(document) }.Concat(lines.Take(24)).FirstOrDefault(Blocked.IsMatch);
        if (restriction != null)
            return new { waiting = "站点提示 " + restriction };

        int visiblePage = VisiblePageNumber(window);
        var activePage = nodes.FirstOrDefault(item => HasClass(item, "number") && HasClass(item, "active"));
        bool activeMatches = activePage != null && Text(activePage) == number.ToString(CultureInfo.InvariantCulture);
        bool updatedInPlace = advancedWithButton && visiblePage == loadedAddressPage && activeMatches;
        if ((visiblePage != number && !updatedInPlace)
            || (activePage != null && !activeMatches))
            return new { waiting = "浏览器还未显示目标页码 " + number };

        var cards = nodes.Where(item => HasClass(item, "project-card")).ToArray();
        var rows = cards.Length > 0 ? cards.Select(ReadRow).ToArray() : ReadFlattenedRows(nodes);
        Match count = lines.Select(line => Count.Match(line)).FirstOrDefault(match => match.Success);
        int totalValue;
        int? total = count != null && int.TryParse(count.Groups[1].Value.Replace(",", ""), out totalValue)
            ? (int?)totalValue : null;
        bool empty = lines.Any(line => line == "无搜索结果" || line == "没有找到相关结果");
        if (rows.Length == 0)
        {
            if (number == 1 && (total == 0 || empty))
                return new { rows = rows, total = total, last = true, descending = false };
            return new { waiting = "未读到公告卡片" };
        }

        next = NextLink(nodes, number + 1);
        loadedPage = number;
        loadedAddressPage = visiblePage;
        bool descending = nodes.Any(item => HasClass(item, "active") && Regex.IsMatch(Name(item),
            @"^(?:发布日期|发布时间)(?:倒序|从新到旧)$"));
        return new { rows = rows, total = total, last = next == null && nextError == null, descending = descending };
    }

    private AutomationElement NextLink(AutomationElement[] nodes, int number)
    {
        nextError = null;
        var nextControl = nodes.FirstOrDefault(item => (item.Cached.ControlType == ControlType.Button
            || item.Cached.ControlType == ControlType.Hyperlink) && (HasClass(item, "btn-next") || Name(item) == "下一页"));
        if (nextControl != null && (!nextControl.Cached.IsEnabled || HasClass(nextControl, "disabled")))
            return null;
        var links = nodes.Where(item => item.Cached.ControlType == ControlType.Hyperlink && item.Cached.IsEnabled);
        var numberedLink = links.Where(item =>
        {
            Uri address;
            return Uri.TryCreate(entry, CachedValue(item), out address) && PageNumber(address) == number;
        }).ToArray();
        // The old list uses real hyperlinks for every page. Prefer its next link
        // when both the numbered link and the next link lead to the target.
        var link = numberedLink.FirstOrDefault(item => HasClass(item, "btn-next") || Name(item) == "下一页")
            ?? numberedLink.FirstOrDefault();
        if (link != null)
            return link;
        if (nextControl != null)
        {
            if (nextControl.Cached.ControlType == ControlType.Button && CachedValue(nextControl).Length == 0)
                return nextControl;
            nextError = "「下一页」控件缺少第 " + number + " 页的有效链接。";
        }
        return null;
    }

    private object Advance(int number)
    {
        if (loadedPage + 1 != number || next == null)
            return new { error = nextError ?? "找不到可打开第 " + number + " 页的「下一页」控件。" };
        try
        {
            object pattern;
            if (next.TryGetCurrentPattern(ScrollItemPattern.Pattern, out pattern))
            {
                ((ScrollItemPattern)pattern).ScrollIntoView();
                Thread.Sleep(220);
            }
            ((InvokePattern)next.GetCurrentPattern(InvokePattern.Pattern)).Invoke();
            advancedWithButton = next.Cached.ControlType == ControlType.Button;
            focusedTab = false;
            next = null;
            return new { };
        }
        catch (ElementNotAvailableException)
        {
            return new { error = "翻页前公告列表已更新，无法打开第 " + number + " 页。" };
        }
    }

    private object ReadRow(AutomationElement card)
    {
        try
        {
            var nodes = Descendants(card).ToArray();
            var links = nodes.Where(item => item.Cached.ControlType == ControlType.Hyperlink).ToArray();
            var link = links.FirstOrDefault(item => HasClass(item, "content-type"))
                ?? links.FirstOrDefault(item => IsDetail(CachedValue(item))) ?? links.FirstOrDefault();
            // In jdzy the method badge comes before the type badge.
            var category = nodes.Where(item => HasClass(item, "project-tag")).Skip(1).FirstOrDefault();
            string label = category != null ? Text(category) : TypeBeforeLink(nodes.TakeWhile(item => item != link));
            return NoticeRow(link, nodes, label);
        }
        catch (Exception error)
        {
            if (!(error is ElementNotAvailableException) && !(error is COMException) && !(error is InvalidOperationException))
                throw;
            return new { title = "", day = "", category = "", url = "", identity = "", error = "读取公告失败（" + error.Message + "）" };
        }
    }

    private object[] ReadFlattenedRows(AutomationElement[] nodes)
    {
        // Some Chrome accessibility views omit grouping elements. The original
        // reader associates the text following a detail hyperlink with that row.
        var positions = Enumerable.Range(0, nodes.Length).Where(index =>
            nodes[index].Cached.ControlType == ControlType.Hyperlink && IsDetail(CachedValue(nodes[index]))).ToArray();
        var rows = new object[positions.Length];
        for (int index = 0; index < positions.Length; index++)
        {
            int position = positions[index];
            int previous = index == 0 ? 0 : positions[index - 1] + 1;
            int end = index + 1 < positions.Length ? positions[index + 1] : nodes.Length;
            string label = TypeBeforeLink(nodes.Skip(previous).Take(position - previous));
            rows[index] = NoticeRow(nodes[position], nodes.Skip(position + 1).Take(end - position - 1).ToArray(), label);
        }
        return rows;
    }

    private static string TypeBeforeLink(IEnumerable<AutomationElement> nodes)
    {
        string label = nodes.Where(item => item.Cached.ControlType == ControlType.Text)
            .Select(Name).LastOrDefault(name => name.Length > 0) ?? "";
        return TypeLabel.IsMatch(label) ? label : "";
    }

    private object NoticeRow(AutomationElement link, AutomationElement[] nodes, string label)
    {
        string url = link != null ? CachedValue(link) : "";
        string title = link != null ? Name(link) : "";
        Uri address;
        string identity = IsDetail(url) && Uri.TryCreate(entry, url, out address) ? address.AbsolutePath.TrimEnd('/')
            : string.Join("|", nodes.Where(item => item.Cached.ControlType == ControlType.Text).Select(Name));
        return new { title = title, day = PublishedDate(nodes), category = label, url = url, identity = identity, error = "" };
    }

    private static string PublishedDate(AutomationElement[] nodes)
    {
        // Prefer a date inside the same metadata element. Chrome can expose its
        // label and date as separate Text controls, as in the original reader.
        var fields = nodes.Where(item => HasClass(item, "desc-item")).Select(Text)
            .Concat(nodes.Where(item => item.Cached.ControlType == ControlType.Text).Select(Name)).ToArray();
        for (int index = 0; index < fields.Length; index++)
        {
            var match = DateLabel.Match(fields[index]);
            if (!match.Success)
                continue;
            string value = match.Groups[1].Value.Trim();
            if (value.Length != 0)
                return value.Length > 10 && Day.IsMatch(value) ? value.Substring(0, 10) : value;
            if (index + 1 < fields.Length && Day.IsMatch(fields[index + 1]))
                return fields[index + 1].Substring(0, 10);
        }
        return "";
    }
}
