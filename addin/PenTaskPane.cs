using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace SwPen
{
    public sealed class PenTaskPane : UserControl
    {
        private readonly FlowLayoutPanel layout;
        private readonly Button start;
        private readonly Button read;
        private readonly Button apply;
        private readonly Button check;
        private readonly TextBox distance;
        private readonly Label status;
        private readonly Panel numeric;
        private readonly PenWorker worker;
        private TaskPaneHostWindow hostWindow;
        private bool busy;
        private bool canApply;
        private bool discardWorkerTarget;
        public event Action<string, Dictionary<string, object>> OperationFinished;
        public event Action OperationStarted;
        public bool IsBusy { get { return busy; } }

        public void DiscardEditTarget()
        {
            canApply = false;
            discardWorkerTarget = true;
            distance.Clear();
            UpdateControls();
        }

        public PenTaskPane(string projectRoot, int processId)
        {
            worker = new PenWorker(projectRoot, processId);
            Name = "SwPenTaskPane";
            BackColor = Color.FromArgb(244, 246, 248);
            Font = new Font("Microsoft YaHei UI", 10F);
            AutoScaleMode = AutoScaleMode.Dpi;
            Dock = DockStyle.Fill;
            layout = new FlowLayoutPanel();
            layout.Dock = DockStyle.Fill;
            layout.FlowDirection = FlowDirection.TopDown;
            layout.WrapContents = false;
            layout.AutoScroll = true;
            layout.Padding = new Padding(12);
            Controls.Add(layout);
            Label heading = AddLabel("选面，然后推拉");
            heading.Font = new Font(Font.FontFamily, 19F, FontStyle.Bold);
            AddLabel("SolidWorks 原生特征 · 毫米");
            AddLabel("选平面即出现箭头与数值标签。\n拖箭头松手应用；点数值精确输入。\n下方保留原生移动面的备用操作。");
            start = AddButton("推拉已选平面", "StartMove");
            read = AddButton("读入已确认的推拉距离", "ReadDistance");
            AddLabel("本次移动距离（mm，正数）");
            numeric = new Panel();
            numeric.Height = 56;
            numeric.Margin = new Padding(0, 0, 0, 8);
            apply = new Button();
            apply.Name = "ApplyDistance";
            apply.Text = "应用";
            apply.Dock = DockStyle.Right;
            apply.Width = 80;
            apply.Font = new Font(Font.FontFamily, 12F);
            distance = new TextBox();
            distance.Name = "Distance";
            distance.AccessibleName = "本次移动距离（毫米）";
            distance.Font = new Font(Font.FontFamily, 19F);
            distance.Dock = DockStyle.Fill;
            Panel input = new Panel();
            input.Dock = DockStyle.Fill;
            input.Padding = new Padding(0, 5, 8, 0);
            input.Controls.Add(distance);
            numeric.Controls.Add(input);
            numeric.Controls.Add(apply);
            layout.Controls.Add(numeric);
            AddLabel("保留原方向；不是最终总厚度。");
            check = AddButton("确认后实测", "Measure");
            status = AddLabel("等待选面。\n装配体请先单独打开零件。");
            status.Name = "OperationStatus";
            status.AccessibleName = "推拉操作状态";
            status.Margin = new Padding(0, 8, 0, 16);
            AddLabel("原生特征随零件保存，使用 Ctrl+S。\n原生红叉取消；修改后可用原生撤销。\n仅支持单个实体平面的法向推拉。");
            start.Click += delegate { Run("start"); };
            read.Click += delegate { Run("read"); };
            apply.Click += delegate { Run("apply"); };
            check.Click += delegate { Run("check"); };
            distance.KeyDown += delegate(object sender, KeyEventArgs e)
            {
                if (e.KeyCode == Keys.Enter)
                {
                    e.Handled = true;
                    e.SuppressKeyPress = true;
                    Run("apply");
                }
            };
            layout.SizeChanged += delegate { FitWidth(); };
            FitWidth();
            UpdateControls();
        }

        private Label AddLabel(string text)
        {
            Label label = new Label();
            label.AutoSize = true;
            label.Text = text;
            label.Margin = new Padding(0, 0, 0, 10);
            layout.Controls.Add(label);
            return label;
        }

        private Button AddButton(string text, string name)
        {
            Button button = new Button();
            button.Text = text;
            button.Name = name;
            button.Font = new Font(Font.FontFamily, 12F);
            button.Height = 54;
            button.Margin = new Padding(0, 0, 0, 8);
            layout.Controls.Add(button);
            return button;
        }

        private void FitWidth()
        {
            int width = Math.Max(160, layout.ClientSize.Width - 30 - SystemInformation.VerticalScrollBarWidth);
            foreach (Control control in layout.Controls)
            {
                control.MaximumSize = new Size(width, control is Label ? 0 : Int32.MaxValue);
                control.Width = width;
            }
        }

        private void UpdateControls()
        {
            start.Enabled = read.Enabled = check.Enabled = !busy;
            apply.Enabled = distance.Enabled = !busy && canApply;
        }

        public bool Run(string command, string input = null, Dictionary<string, object> expected = null)
        {
            if (busy || IsDisposed || ((command == "apply" || command == "direct_apply") && !canApply)) return false;
            if (input != null) distance.Text = input;
            Dictionary<string, object> request = new Dictionary<string, object>();
            request["command"] = command;
            if (expected != null) request["expected"] = expected;
            bool direct = command == "direct_create" || command == "direct_apply";
            if (command == "apply" || direct)
            {
                double value;
                if ((!Double.TryParse(distance.Text.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out value)
                     && !Double.TryParse(distance.Text.Trim(), NumberStyles.Float, CultureInfo.CurrentCulture, out value))
                    || Double.IsNaN(value) || Double.IsInfinity(value) || (direct ? Math.Abs(value) <= .000001 : value <= 0))
                {
                    status.Text = direct ? "请输入非零有限毫米数值；负数向内。" : "请输入大于 0 的有限毫米数值，例如 2.5。";
                    if (OperationFinished != null) OperationFinished(command, new Dictionary<string, object> {
                        { "ok", false }, { "can_apply", canApply }, { "message", status.Text }
                    });
                    return false;
                }
                request["distance_mm"] = value;
            }
            request["discard_target"] = discardWorkerTarget;
            discardWorkerTarget = false;
            if (command == "start" || command == "prepare" || command == "read" || command == "read_new")
            {
                canApply = false;
                distance.Clear();
            }
            busy = true;
            status.Text = "正在处理并回读几何，请稍候…";
            UpdateControls();
            if (OperationStarted != null) OperationStarted();
            // Keep the SolidWorks UI thread available for the worker's COM calls.
            Task.Run(delegate { return worker.Send(request); }).ContinueWith(delegate(Task<Dictionary<string, object>> task)
            {
                if (IsDisposed || !IsHandleCreated) return;
                try
                {
                    BeginInvoke(new Action(delegate
                    {
                        if (IsDisposed) return;
                        busy = false;
                        Dictionary<string, object> response;
                        if (task.IsFaulted)
                        {
                            discardWorkerTarget = true;
                            canApply = false;
                            status.Text = "连接未通过，请检查模型；修改可能已经写入。\n" + task.Exception.GetBaseException().Message;
                            response = new Dictionary<string, object> {
                                { "ok", false }, { "can_apply", false }, { "message", status.Text }
                            };
                        }
                        else
                        {
                            Dictionary<string, object> result = task.Result;
                            response = result;
                            canApply = result.ContainsKey("can_apply") && Convert.ToBoolean(result["can_apply"]);
                            status.Text = Convert.ToString(result["message"]);
                            if (result.ContainsKey("distance_mm"))
                                distance.Text = Convert.ToDouble(result["distance_mm"]).ToString("G12", CultureInfo.InvariantCulture);
                        }
                        UpdateControls();
                        if (command == "read" && canApply)
                        {
                            distance.Focus();
                            distance.SelectAll();
                        }
                        if (OperationFinished != null) OperationFinished(command, response);
                    }));
                }
                catch (InvalidOperationException) { }
            });
            return true;
        }

        public void AttachToHost()
        {
            hostWindow = new TaskPaneHostWindow(this);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                if (hostWindow != null) hostWindow.ReleaseHandle();
                worker.Dispose();
            }
            base.Dispose(disposing);
        }
    }

    internal sealed class TaskPaneHostWindow : NativeWindow
    {
        [StructLayout(LayoutKind.Sequential)]
        private struct ClientRect { public int Left, Top, Right, Bottom; }

        [DllImport("user32.dll")]
        private static extern IntPtr GetParent(IntPtr window);

        [DllImport("user32.dll")]
        private static extern bool GetClientRect(IntPtr window, out ClientRect rectangle);

        private readonly Control content;

        public TaskPaneHostWindow(Control control)
        {
            content = control;
            IntPtr parent = GetParent(control.Handle);
            if (parent == IntPtr.Zero) throw new InvalidOperationException("任务窗格没有原生宿主。");
            AssignHandle(parent);
            FitContent();
        }

        private void FitContent()
        {
            ClientRect bounds;
            if (!content.IsDisposed && GetClientRect(Handle, out bounds))
                content.SetBounds(0, 0, bounds.Right - bounds.Left, bounds.Bottom - bounds.Top);
        }

        protected override void WndProc(ref Message message)
        {
            base.WndProc(ref message);
            // DockStyle cannot track a non-WinForms parent window.
            if (message.Msg == 0x0005) FitContent();
        }
    }

    internal sealed class PenWorker : IDisposable
    {
        private readonly string projectRoot;
        private readonly int processId;
        private Process process;
        private StreamWriter input;
        private volatile bool disposed;
        private readonly JavaScriptSerializer json = new JavaScriptSerializer();
        private string lastError = "";

        public PenWorker(string root, int hostProcessId)
        {
            projectRoot = root;
            processId = hostProcessId;
        }

        public Dictionary<string, object> Send(Dictionary<string, object> request)
        {
            if (disposed) throw new ObjectDisposedException("PenWorker");
            if (process == null || process.HasExited)
            {
                string python = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
                    @".dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe");
                string script = Path.Combine(projectRoot, "pen_worker.py");
                if (!File.Exists(python) || !File.Exists(script))
                    throw new FileNotFoundException("找不到 Python 运行时或几何校验桥，请检查加载项安装目录。");
                ProcessStartInfo info = new ProcessStartInfo(python,
                    "-B -u \"" + script + "\" --process-id " + processId.ToString(CultureInfo.InvariantCulture));
                info.WorkingDirectory = projectRoot;
                info.UseShellExecute = false;
                info.CreateNoWindow = true;
                info.RedirectStandardInput = true;
                info.RedirectStandardOutput = true;
                info.RedirectStandardError = true;
                info.StandardOutputEncoding = new UTF8Encoding(false);
                info.StandardErrorEncoding = new UTF8Encoding(false);
                info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                Process child = new Process();
                child.StartInfo = info;
                child.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e)
                {
                    if (!String.IsNullOrEmpty(e.Data)) lastError = e.Data;
                };
                child.Start();
                child.BeginErrorReadLine();
                input = new StreamWriter(child.StandardInput.BaseStream, new UTF8Encoding(false));
                process = child;
                if (disposed)
                {
                    input.Close();
                    throw new ObjectDisposedException("PenWorker");
                }
            }
            if (process.HasExited) throw new IOException("几何校验桥已退出。请重新加载加载项。\n" + lastError);
            input.WriteLine(json.Serialize(request));
            input.Flush();
            string response = process.StandardOutput.ReadLine();
            if (response == null) throw new IOException("几何校验桥未返回结果。请检查模型。\n" + lastError);
            Dictionary<string, object> result = json.Deserialize<Dictionary<string, object>>(response);
            if (result == null || !result.ContainsKey("message") || !result.ContainsKey("completed")
                || Convert.ToBoolean(result["completed"]))
                throw new IOException("几何校验桥返回了无效结果。");
            return result;
        }

        public void Dispose()
        {
            disposed = true;
            Process child = process;
            if (child != null)
            {
                // EOF lets an authorized in-flight CAD operation finish; never kill its process.
                try { input.Close(); }
                catch (InvalidOperationException) { }
                catch (IOException) { }
            }
        }
    }
}
