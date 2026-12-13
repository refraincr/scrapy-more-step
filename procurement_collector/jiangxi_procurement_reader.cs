using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.RegularExpressions;
using System.Web;
using System.Windows.Automation;

internal sealed partial class SunshineReader
{
    private sealed class JiangxiProcurementReader
    {
        private const string Region = "景德镇市";
        private static readonly Regex Timestamp = new Regex(@"^\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}:\d{2})?$");
        private static readonly Regex Category = new Regex(@"^公告类型(?:\s*[:：]\s*(.*))?$");
        private static readonly Regex QueryEndDate = new Regex(@"查询日期到\s*(\d{4}-\d{2}-\d{2})");
        private readonly SunshineReader chrome;
        private string start;
        private string end;
        private Result initialResult;
        private Result beforeSearch;
        private bool submitted;
        private int expectedPage = 1;
        private Result loaded;
        private string listTab;
        private HashSet<string> tabsBeforeDetail;
        private string detailTab;
        private Row detailRow;
        private bool detailInListTab;
        private bool backInvoked;

        private sealed class Row
        {
            public string title { get; set; }
            public string day { get; set; }
            public string category { get; set; }
            public string url { get; set; }
            public string identity { get; set; }
            public string error { get; set; }
            internal AutomationElement Element;
        }

        private sealed class Result
        {
            internal Row[] Rows;
            internal int Total;
            internal int Page;
            internal string QueryEnd;
            internal AutomationElement Next;

            internal bool SameRows(Result other)
            {
                return other != null && Rows.Select(row => row.identity).SequenceEqual(other.Rows.Select(row => row.identity));
            }

            internal bool SameResult(Result other)
            {
                return other != null && Total == other.Total && QueryEnd == other.QueryEnd && SameRows(other);
            }
        }

        internal JiangxiProcurementReader(SunshineReader chrome)
        {
            this.chrome = chrome;
        }

        internal void Run()
        {
            string command;
            while ((command = Console.ReadLine()) != null)
            {
                try { Send(Handle(command.Split(' '))); }
                catch (ElementNotAvailableException)
                {
                    Send(Wait("浏览器正在更新页面"));
                }
                catch (InvalidOperationException error)
                {
                    Send(new { error = "无法操作江西省政府采购网控件（" + error.Message + "）" });
                }
            }
        }

        private object Handle(string[] command)
        {
            if (command.Length == 3 && command[0] == "search" && start == null)
            {
                DateTime first, last;
                if (DateTime.TryParseExact(command[1], "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out first)
                    && DateTime.TryParseExact(command[2], "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out last)
                    && first <= last)
                {
                    start = command[1] + " 00:00:00";
                    end = command[2] + " 23:59:59";
                    return new { };
                }
            }
            if (start == null)
                return new { error = "未收到有效的发布日期范围。" };
            chrome.browser.Refresh();
            if (chrome.browser.HasExited)
                return new { error = "采集窗口已关闭。" };
            IntPtr handle = chrome.browser.MainWindowHandle;
            if (handle == IntPtr.Zero)
                return Wait("采集窗口尚未打开");
            var window = AutomationElement.FromHandle(handle);
            if (window.Current.ProcessId != chrome.browser.Id)
                return new { error = "无法确认本次启动的采集窗口。" };

            if (command.Length == 1 && command[0] == "return")
                return ReturnToList(window);
            var document = chrome.WebDocument(window);
            if (document == null)
                return Wait("采集窗口尚未加载网页");
            var nodes = Descendants(document).ToArray();
            string restriction = new[] { Name(document) }.Concat(TextNodes(nodes).Select(Name).Take(24))
                .FirstOrDefault(Blocked.IsMatch);
            if (restriction != null)
                return Wait("站点提示 " + restriction);
            if (command[0] == "detail" && (command.Length == 1 || (command.Length == 2 && command[1] == "projects")))
                return ReadDetail(window, document, nodes, command.Length == 2);

            int number;
            if (command.Length != 2 || !int.TryParse(command[1], out number) || number < 1)
                return new { error = "收到无效的江西省政府采购网读取命令。" };
            if (!IsList(document))
                return Wait("请打开江西省政府采购网的公告搜索列表");
            var result = Snapshot(nodes);
            switch (command[0])
            {
                case "read": return ReadPage(window, nodes, number, result);
                case "jump": return Jump(nodes, number, result);
                case "next": return Advance(nodes, number, result);
                case "open": return OpenDetail(window, nodes, number, result);
                default: return new { error = "收到无效的江西省政府采购网读取命令。" };
            }
        }

        private static object Wait(string reason)
        {
            return new { waiting = reason };
        }

        private static IEnumerable<AutomationElement> TextNodes(IEnumerable<AutomationElement> nodes)
        {
            return nodes.Where(item => item.Cached.ControlType == ControlType.Text);
        }

        private static AutomationElement ByClass(IEnumerable<AutomationElement> nodes, string cssClass)
        {
            return nodes.FirstOrDefault(item => HasClass(item, cssClass));
        }

        private static AutomationElement Edit(IEnumerable<AutomationElement> nodes, string name)
        {
            return nodes.FirstOrDefault(item => item.Cached.ControlType == ControlType.Edit && Name(item) == name);
        }

        private static bool Invoke(AutomationElement element)
        {
            object pattern;
            if (element == null || !element.Current.IsEnabled || !element.TryGetCurrentPattern(InvokePattern.Pattern, out pattern))
                return false;
            ((InvokePattern)pattern).Invoke();
            return true;
        }

        private void ApplyForm(AutomationElement[] nodes)
        {
            var region = Edit(nodes, "请选择区划");
            if (region == null)
                return;
            if (CachedValue(region) != Region)
            {
                var option = nodes.FirstOrDefault(item => item.Cached.ControlType == ControlType.TreeItem
                    && TextNodes(Descendants(item)).Any(text => Name(text) == Region));
                if (option == null)
                {
                    var selector = nodes.FirstOrDefault(item => HasClass(item, "el-select") && Descendants(item).Contains(region));
                    Invoke(selector);
                }
                else
                {
                    object pattern;
                    if (option.TryGetCurrentPattern(SelectionItemPattern.Pattern, out pattern))
                        ((SelectionItemPattern)pattern).Select();
                }
                return;
            }

            var picker = ByClass(nodes, "el-date-range-picker");
            if (picker == null)
            {
                Invoke(ByClass(nodes, "el-date-editor--datetimerange"));
                return;
            }
            var fields = Descendants(picker).ToArray();
            // Setting one field can rebuild the other picker controls.
            if (SetField(fields, "开始日期", start.Substring(0, 10))
                && SetField(fields, "结束日期", end.Substring(0, 10))
                && SetField(fields, "开始时间", "00:00:00")
                && SetField(fields, "结束时间", "23:59:59"))
            {
                Invoke(fields.FirstOrDefault(item => Name(item) == "确定" && HasClass(item, "el-picker-panel__link-btn")));
            }
        }

        private static bool SetField(AutomationElement[] nodes, string name, string value)
        {
            var edit = Edit(nodes, name);
            if (edit == null)
                return false;
            if (CachedValue(edit) == value)
                return true;
            object pattern;
            if (edit.TryGetCurrentPattern(ValuePattern.Pattern, out pattern) && !((ValuePattern)pattern).Current.IsReadOnly)
                ((ValuePattern)pattern).SetValue(value);
            return false;
        }

        private bool FormMatches(AutomationElement[] nodes)
        {
            var inputs = nodes.Where(item => HasClass(item, "el-range-input")).ToArray();
            var region = Edit(nodes, "请选择区划");
            return region != null && CachedValue(region) == Region
                && inputs.Length == 2 && CachedValue(inputs[0]) == start && CachedValue(inputs[1]) == end;
        }

        private object ReadPage(AutomationElement window, AutomationElement[] nodes, int number, Result result)
        {
            if (number != expectedPage)
                return new { error = "读取页码与已请求的页码不一致。" };
            if (!FormMatches(nodes))
            {
                if (number > 1 || loaded != null)
                    return Wait("请恢复景德镇市及本次采集的发布日期范围");
                if (initialResult == null)
                    initialResult = result;
                submitted = false;
                ApplyForm(nodes);
                return Wait("正在选择景德镇市及发布日期范围");
            }
            if (!submitted)
            {
                beforeSearch = result;
                submitted = Invoke(ByClass(nodes, "megaloscope"));
                return Wait(submitted ? "已提交查询，等待公告结果刷新" : "等待页面的搜索按钮");
            }
            if (result == null)
                return Wait("等待查询结果和分页信息");
            if (result.QueryEnd != end.Substring(0, 10))
                return Wait("查询结果栏尚未显示所选结束日期");
            if (result.Page != number)
                return Wait("等待公告列表切换到第 " + number + " 页");
            // The summary can refresh before the old list is replaced.
            if (loaded == null && result.SameRows(beforeSearch) && result.Rows.Any(row =>
                row.day.Length > 0 && (string.CompareOrdinal(row.day, start.Substring(0, 10)) < 0
                    || string.CompareOrdinal(row.day, end.Substring(0, 10)) > 0)))
                return Wait("查询前的公告列表仍包含发布日期范围外的记录");
            if (loaded == null && result.SameResult(beforeSearch)
                && (initialResult == null || result.SameResult(initialResult)))
                return Wait("站点仍显示提交查询前的公告列表");
            if (loaded != null && loaded.Page != number && result.SameRows(loaded))
                return Wait("翻页后公告列表尚未刷新");
            var active = SelectedTab(window);
            if (active == null)
                return Wait("无法确认公告列表所在的 Chrome 标签页");
            listTab = TabKey(active);
            loaded = result;
            return new { rows = result.Rows, total = result.Total, last = result.Next == null || !result.Next.Cached.IsEnabled };
        }

        private Result Snapshot(AutomationElement[] nodes)
        {
            var count = ByClass(nodes, "conditionwrap_list");
            if (count == null)
                return null;
            var summary = TextNodes(Descendants(count)).Select(Name).ToArray();
            int total;
            string totalText = summary.FirstOrDefault(text => int.TryParse(text.Replace(",", ""), out total));
            var queryEnd = QueryEndDate.Match(string.Join(" ", summary));
            if (!queryEnd.Success || totalText == null || !int.TryParse(totalText.Replace(",", ""), out total))
                return null;
            var list = ByClass(nodes, "contentListUl");
            var rows = list == null ? new Row[0] : list.CachedChildren.Cast<AutomationElement>()
                .Where(item => item.Cached.ControlType == ControlType.ListItem).Select(ReadRow).ToArray();
            if (total == 0 && rows.Length == 0)
                return new Result { Rows = rows, Total = 0, Page = 1, QueryEnd = queryEnd.Groups[1].Value };
            var page = nodes.FirstOrDefault(item => HasClass(item, "number") && HasClass(item, "active"));
            int current;
            var next = ByClass(nodes, "btn-next");
            if (rows.Length == 0 || page == null || !int.TryParse(Name(page), out current) || next == null)
                return null;
            return new Result { Rows = rows, Total = total, Page = current, Next = next, QueryEnd = queryEnd.Groups[1].Value };
        }

        private Row ReadRow(AutomationElement item)
        {
            var nodes = Descendants(item).ToArray();
            var lines = TextNodes(nodes).Select(Name).Where(name => name.Length > 0 && name != "•").ToArray();
            var link = nodes.FirstOrDefault(node => node.Cached.ControlType == ControlType.Hyperlink
                && DetailAddress(CachedValue(node)) != null);
            int dateIndex = Array.FindIndex(lines, text => Timestamp.IsMatch(text));
            string title = link == null ? "" : Name(link);
            string category = "";
            var titleParts = new List<string>();
            for (int index = 0; index < lines.Length; index++)
            {
                var match = Category.Match(lines[index]);
                if (match.Success)
                {
                    category = match.Groups[1].Value.Trim();
                    if (category == "" && index + 1 < lines.Length
                        && dateIndex != index + 1 && !Regex.IsMatch(lines[index + 1], @"[:：]"))
                        category = lines[++index];
                }
                else if (index < dateIndex || (index == 0 && dateIndex < 0))
                    titleParts.Add(lines[index]);
            }
            if (title.Length == 0)
                title = string.Join(" ", titleParts);
            string url = link == null ? "" : CachedValue(link);
            return new Row {
                title = title, day = dateIndex < 0 ? "" : lines[dateIndex].Substring(0, 10), category = category,
                url = url, identity = Name(item) + "|" + string.Join("|", lines) + "|" + url,
                error = "", Element = link ?? item,
            };
        }

        private bool IsList(AutomationElement document)
        {
            Uri address;
            return Uri.TryCreate(CachedValue(document), UriKind.Absolute, out address) && chrome.SameOrigin(address)
                && address.AbsolutePath == chrome.entry.AbsolutePath;
        }

        private Uri DetailAddress(string value)
        {
            Uri address;
            if (Uri.TryCreate(chrome.entry, value, out address) && chrome.SameOrigin(address) && address.UserInfo.Length == 0
                && address.AbsolutePath == "/maincms-web/articleJx")
            {
                var ids = HttpUtility.ParseQueryString(address.Query).GetValues("id");
                if (ids != null && ids.Length == 1 && Regex.IsMatch(ids[0], @"^[0-9a-fA-F-]+$"))
                    return address;
            }
            return null;
        }

        private bool MatchesLoaded(AutomationElement[] nodes, Result result)
        {
            return FormMatches(nodes) && result != null && loaded != null && loaded.Page == result.Page && result.SameResult(loaded);
        }

        private object Jump(AutomationElement[] nodes, int number, Result result)
        {
            if (expectedPage != 1 || number <= 1)
                return new { error = "仅可在确认查询首页后跳到指定起始页。" };
            if (!MatchesLoaded(nodes, result))
                return Wait("等待确认查询首页");

            // Element UI always includes the final page in the numbered pager.
            var pager = ByClass(nodes, "el-pager");
            var final = pager == null ? null : Descendants(pager).LastOrDefault(item => HasClass(item, "number"));
            int last;
            if (final != null && int.TryParse(Name(final), out last) && number > last)
                return new { error = "当前查询只有 " + last + " 页，无法跳到第 " + number + " 页。" };

            // Chrome may omit the presentational wrapper classes from its accessibility tree.
            var label = Array.FindIndex(nodes, item => item.Cached.ControlType == ControlType.Text && Name(item) == "前往");
            var field = label < 0 ? null : nodes.Skip(label + 1)
                .TakeWhile(item => item.Cached.ControlType != ControlType.Text || Name(item) != "页")
                .FirstOrDefault(item => item.Cached.ControlType == ControlType.Spinner
                    || (item.Cached.ControlType == ControlType.Edit && HasClass(item, "el-input__inner")));
            if (field == null)
                return Wait("未找到分页的「前往」输入框");
            object pattern;
            if (!field.TryGetCurrentPattern(ValuePattern.Pattern, out pattern)
                || ((ValuePattern)pattern).Current.IsReadOnly)
                return new { error = "无法输入要前往的页码。" };

            var focusAfterEntry = ByClass(nodes, "megaloscope");
            if (focusAfterEntry == null)
                return Wait("未找到用于确认跳页输入的搜索控件");
            field.SetFocus();
            ((ValuePattern)pattern).SetValue(number.ToString(CultureInfo.InvariantCulture));
            // Leaving the input commits Element UI's change event without invoking the search button.
            focusAfterEntry.SetFocus();
            expectedPage = number;
            return new { };
        }

        private object Advance(AutomationElement[] nodes, int number, Result result)
        {
            if (number != expectedPage + 1)
                return new { error = "申请翻页的页码不连续。" };
            if (!MatchesLoaded(nodes, result) || result.Next == null)
                return Wait("翻页前请恢复原查询条件及第 " + expectedPage + " 页公告列表");
            if (!Invoke(result.Next))
                return new { error = "无法操作第 " + number + " 页的「下一页」控件。" };
            expectedPage = number;
            return new { };
        }

        private static AutomationElement[] Tabs(AutomationElement window)
        {
            return window.FindAll(TreeScope.Descendants, Control(ControlType.TabItem)).Cast<AutomationElement>().ToArray();
        }

        private static bool IsSelected(AutomationElement tab)
        {
            object pattern;
            return tab.TryGetCurrentPattern(SelectionItemPattern.Pattern, out pattern)
                && ((SelectionItemPattern)pattern).Current.IsSelected;
        }

        private static AutomationElement SelectedTab(AutomationElement window)
        {
            return Tabs(window).FirstOrDefault(IsSelected);
        }

        private static string TabKey(AutomationElement tab)
        {
            return string.Join(",", tab.GetRuntimeId());
        }

        private object OpenDetail(AutomationElement window, AutomationElement[] nodes, int position, Result result)
        {
            if (!MatchesLoaded(nodes, result) || position > result.Rows.Length)
                return new { error = "打开详情前公告列表已改变。" };
            var tabs = Tabs(window);
            var active = tabs.FirstOrDefault(IsSelected);
            if (active == null || TabKey(active) != listTab)
                return new { error = "打开详情前无法确认公告列表标签页。" };
            tabsBeforeDetail = new HashSet<string>(tabs.Select(TabKey));
            detailTab = null;
            detailInListTab = false;
            backInvoked = false;
            detailRow = result.Rows[position - 1];
            if (!Invoke(detailRow.Element))
                return new { error = "公告行没有可调用的详情入口。" };
            return new { };
        }

        private object ReadDetail(AutomationElement window, AutomationElement document, AutomationElement[] nodes,
                                  bool readProjects)
        {
            string documentAddress = CachedValue(document);
            var active = SelectedTab(window);
            if (active == null || tabsBeforeDetail == null || detailRow == null || IsList(document))
                return Wait("公告详情页尚未打开");
            Uri visibleAddress;
            if (Uri.TryCreate(documentAddress, UriKind.Absolute, out visibleAddress) && !chrome.SameOrigin(visibleAddress))
                return Wait("公告详情页尚未显示本站内容");
            string key = TabKey(active);
            if (key != listTab && tabsBeforeDetail.Contains(key))
                return Wait("无法确认当前标签页由本条公告打开");
            var headline = ByClass(nodes, "articleTitle");
            if (headline == null || NormalizeTitle(Text(headline)) != NormalizeTitle(detailRow.title))
                return Wait("详情页尚未显示本条公告的标题");
            detailInListTab = key == listTab;
            detailTab = detailInListTab ? null : key;
            var address = DetailAddress(documentAddress);
            string url = address == null ? "" : address.AbsoluteUri;
            if (!readProjects)
                return new { url = url };
            var body = ByClass(nodes, "articleMsg");
            if (body == null)
                return Wait("公告详情尚未加载采购意向正文");
            var projects = ReadProjectNames(body).Distinct().ToArray();
            if (projects.Length == 0)
                return Wait("详情中未读到采购项目名称");
            return new { url = url, projects = projects };
        }

        private static IEnumerable<string> ReadProjectNames(AutomationElement body)
        {
            foreach (var table in Descendants(body).Where(node => node.Cached.ControlType == ControlType.Table))
            {
                int projectColumn = -1;
                foreach (var row in Descendants(table).Where(node => node.Cached.ControlType == ControlType.DataItem))
                {
                    var cells = row.CachedChildren.Cast<AutomationElement>().Where(node =>
                        node.Cached.ControlType == ControlType.DataItem || node.Cached.ControlType == ControlType.HeaderItem)
                        .Select(Text).ToArray();
                    if (cells.Length == 0)
                        continue;
                    int heading = Array.FindIndex(cells, value => Regex.Replace(value, @"\s+", "") == "采购项目名称");
                    if (heading >= 0)
                        projectColumn = heading;
                    else if (projectColumn >= 0 && projectColumn < cells.Length && cells[projectColumn].Length > 0)
                        yield return cells[projectColumn];
                }
            }
        }

        private static string NormalizeTitle(string title)
        {
            return Regex.Replace(title, @"\s+", " ").Trim();
        }

        private object ReturnToList(AutomationElement window)
        {
            if (tabsBeforeDetail == null)
                return new { };
            var tabs = Tabs(window);
            var original = tabs.FirstOrDefault(item => TabKey(item) == listTab);
            if (original == null)
                return new { error = "公告列表标签页已关闭。" };
            if (!IsSelected(original))
            {
                ((SelectionItemPattern)original.GetCurrentPattern(SelectionItemPattern.Pattern)).Select();
                var opened = tabs.FirstOrDefault(item => TabKey(item) == detailTab);
                if (opened != null)
                    Invoke(opened.FindFirst(TreeScope.Descendants,
                        new PropertyCondition(AutomationElement.ClassNameProperty, "TabCloseButton")));
                return Wait("正在返回公告列表标签页");
            }
            var document = chrome.WebDocument(window);
            if (document == null)
                return Wait("等待公告列表显示");
            if (!IsList(document))
            {
                if (!backInvoked && (detailInListTab || DetailAddress(CachedValue(document)) != null))
                    backInvoked = Invoke(window.FindFirst(TreeScope.Descendants,
                        new PropertyCondition(AutomationElement.AutomationIdProperty, "view_1001")));
                return Wait("正在从详情返回公告列表");
            }
            var nodes = Descendants(document).ToArray();
            if (!MatchesLoaded(nodes, Snapshot(nodes)))
                return Wait("等待原查询结果恢复");
            tabsBeforeDetail = null;
            detailTab = null;
            detailRow = null;
            return new { };
        }
    }
}
