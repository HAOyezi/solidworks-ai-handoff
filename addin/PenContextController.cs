using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using SolidWorks.Interop.sldworks;
using SolidWorks.Interop.swpublished;

namespace SwPen
{
    [ComVisible(true)]
    [ClassInterface(ClassInterfaceType.AutoDispatch)]
    public sealed class PenArrowHandler : ISwManipulatorHandler2
    {
        internal Action Begin;
        internal Action<double> Change;
        internal Action Finish;
        internal Action Tap;
        public void OnDirectionFlipped(object manipulator) { }
        public bool OnHandleLmbSelected(object manipulator) { if (Begin != null) Begin(); return true; }
        public void OnHandleSelected(object manipulator, int index) { if (Begin != null) Begin(); }
        public void OnUpdateDrag(object manipulator, int index, object point) { }
        public void OnEndDrag(object manipulator, int index) { if (Finish != null) Finish(); }
        public void OnEndNoDrag(object manipulator, int index) { if (Tap != null) Tap(); }
        public void OnHandleRmbSelected(object manipulator, int index) { }
        public bool OnDelete(object manipulator) { return true; }
        public bool OnDoubleValueChanged(object manipulator, int id, ref double value)
        {
            if (Change != null) Change(value);
            return true;
        }
        public bool OnStringValueChanged(object manipulator, int id, ref string value) { return false; }
        public void OnItemSetFocus(object manipulator, int id) { }
    }

    internal sealed class PenContextController : IDisposable
    {
        [StructLayout(LayoutKind.Sequential)]
        private struct WindowRect { public int Left, Top, Right, Bottom; }
        [DllImport("user32.dll")]
        private static extern bool GetWindowRect(IntPtr window, out WindowRect rectangle);
        [DllImport("user32.dll")]
        private static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")]
        private static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
        [DllImport("user32.dll")]
        private static extern bool IsWindowEnabled(IntPtr window);
        [DllImport("user32.dll")]
        private static extern bool ClientToScreen(IntPtr window, ref Point point);

        private sealed class HostWindow : IWin32Window
        {
            public IntPtr Handle { get; private set; }
            public HostWindow(IntPtr handle) { Handle = handle; }
        }

        private sealed class ViewWatcher : NativeWindow
        {
            [DllImport("user32.dll")]
            private static extern int GetMessagePos();
            [DllImport("user32.dll")]
            private static extern bool ScreenToClient(IntPtr window, ref Point point);

            private readonly Action<Point> clicked;
            internal ViewWatcher(IntPtr handle, Action<Point> action) { clicked = action; AssignHandle(handle); }
            protected override void WndProc(ref Message message)
            {
                if (message.Msg == 0x0201)
                {
                    long lp = message.LParam.ToInt64();
                    clicked(new Point(unchecked((short)lp), unchecked((short)(lp >> 16))));
                }
                else if (message.Msg == 0x0246)
                {
                    int pos = GetMessagePos();
                    Point point = new Point(unchecked((short)pos), unchecked((short)(pos >> 16)));
                    ScreenToClient(Handle, ref point);
                    clicked(point);
                }
                base.WndProc(ref message);
            }
        }

        private readonly ISldWorks app;
        private readonly PenTaskPane panel;
        private readonly PenContextBar popup;
        private readonly Timer timer;
        private readonly HostWindow owner;
        private readonly uint processId;
        private readonly MathUtility math;
        private ModelDoc2 document;
        private PartDoc observedPart;
        private ViewWatcher viewWatcher;
        private string configuration;
        private string reference;
        private string blockedSelection;
        private int stamp;
        private int epoch;
        private int operationEpoch;
        private double[] origin;
        private double[] normal;
        private double arrowLength;
        private double applied;
        private double pending;
        private bool dragging;
        private bool committed;
        private bool internalSelection;
        private bool stale;
        private bool lastViewClick;
        private Point lastClick;
        private bool disposed;
        private string operation;
        private Manipulator manipulator;
        private DragArrowManipulator arrow;
        private PenArrowHandler handler;

        public PenContextController(ISldWorks application, PenTaskPane taskPanel)
        {
            app = application;
            panel = taskPanel;
            math = (MathUtility)app.GetMathUtility();
            owner = new HostWindow(new IntPtr(((Frame)app.Frame()).GetHWndx64()));
            GetWindowThreadProcessId(owner.Handle, out processId);
            popup = new PenContextBar(ApplyText, Dismiss);
            popup.SizeChanged += delegate { PositionPopup(); };
            panel.OperationStarted += OperationStarted;
            panel.OperationFinished += OperationFinished;
            timer = new Timer { Interval = 100 };
            timer.Tick += Tick;
            timer.Start();
        }

        private bool SameDocument()
        {
            return document != null && Object.ReferenceEquals(app.ActiveDoc, document)
                && document.ConfigurationManager.ActiveConfiguration.Name == configuration;
        }

        private string SelectionKey(out Face2 face)
        {
            face = null;
            SelectionMgr manager = (SelectionMgr)document.SelectionManager;
            int count = manager.GetSelectedObjectCount2(-1);
            bool handle = false;
            for (int i = 1; i <= count; i++)
            {
                int type = manager.GetSelectedObjectType3(i, -1);
                if (type == 79 && manipulator != null) { handle = true; continue; }
                if (type != 2 || face != null) return "unsupported";
                face = manager.GetSelectedObject6(i, -1) as Face2;
            }
            if (face == null) return handle && dragging ? reference : "empty";
            byte[] bytes = document.Extension.GetPersistReference3(face) as byte[];
            return bytes == null ? "unsupported" : Convert.ToBase64String(bytes);
        }

        private void Observe(ModelDoc2 current)
        {
            if (observedPart != null)
            {
                try { observedPart.NewSelectionNotify -= NewSelection; }
                catch (COMException) { }
                catch (InvalidComObjectException) { }
            }
            if (viewWatcher != null) { viewWatcher.ReleaseHandle(); viewWatcher = null; }
            observedPart = current as PartDoc;
            if (observedPart != null)
            {
                observedPart.NewSelectionNotify += NewSelection;
                ModelView view = current.ActiveView as ModelView;
                if (view != null) viewWatcher = new ViewWatcher(new IntPtr(view.GetViewHWndx64()), delegate(Point point) {
                    lastViewClick = true;
                    lastClick = point;
                    if (operation != null) stale = true;
                });
            }
        }

        private int NewSelection()
        {
            if (internalSelection || operation == null) return 0;
            try
            {
                Face2 face;
                string key = SelectionKey(out face);
                // Rebuilds clear selection; a different user-selected item invalidates the reply.
                if (!SameDocument() || (key != "empty" && key != reference)) stale = true;
            }
            catch (COMException) { stale = true; }
            catch (InvalidComObjectException) { stale = true; }
            return 0;
        }

        private void RemoveArrow()
        {
            Manipulator old = manipulator;
            manipulator = null;
            arrow = null;
            if (handler != null) { handler.Begin = handler.Finish = handler.Tap = null; handler.Change = null; }
            handler = null;
            if (old != null)
            {
                try { old.Remove(); }
                catch (COMException) { }
                catch (InvalidComObjectException) { }
            }
        }

        private void Reset(bool discard)
        {
            epoch++;
            popup.Hide();
            RemoveArrow();
            dragging = committed = false;
            lastViewClick = false;
            reference = null;
            origin = normal = null;
            applied = pending = 0;
            if (discard) panel.DiscardEditTarget();
        }

        private void Tick(object sender, EventArgs args)
        {
            if (disposed || panel.IsBusy || dragging) return;
            try
            {
                ModelDoc2 current = app.ActiveDoc as ModelDoc2;
                if (current == null || current.GetType() != 1)
                {
                    if (document != null) { Reset(true); Observe(null); document = null; }
                    return;
                }
                if (!Object.ReferenceEquals(current, document) || current.ConfigurationManager.ActiveConfiguration.Name != configuration)
                {
                    Reset(true);
                    Observe(current);
                    document = current;
                    configuration = document.ConfigurationManager.ActiveConfiguration.Name;
                    blockedSelection = null;
                }
                if (!app.IsCommandEnabled(538) || current.SketchManager.ActiveSketch != null)
                {
                    if (reference != null) Reset(true);
                    return;
                }
                Face2 face;
                string key = SelectionKey(out face);
                if (reference != null && stamp != current.GetUpdateStamp()) Reset(true);
                else if (reference != null && key != reference)
                {
                    // Manipulator removal clears the selection asynchronously; only a real
                    // view click means the user let go of the face.
                    if (key == "empty" && !lastViewClick) SelectBoundFace();
                    else Reset(true);
                }
                if (reference != null && lastViewClick && !dragging)
                {
                    lastViewClick = false;
                    // The active manipulator keeps the face selected even on empty-space
                    // clicks, so dismissal must be decided by where the tap landed.
                    if (!ClickOnSubject(face)) { Dismiss(); return; }
                }
                if (key != blockedSelection) blockedSelection = null;
                if (reference == null && face != null && key != blockedSelection
                    && ((Surface)face.GetSurface()).IsPlane() && ((Body2)face.GetBody()).GetType() == 0)
                {
                    reference = key;
                    stamp = document.GetUpdateStamp();
                    normal = (double[])face.Normal;
                    double[] box = (double[])face.GetBox();
                    origin = new double[] { (box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2 };
                    double[] plane = (double[])((Surface)face.GetSurface()).PlaneParams;
                    double correction = 0;
                    for (int i = 0; i < 3; i++) correction += normal[i] * (origin[i] - plane[i + 3]);
                    for (int i = 0; i < 3; i++) origin[i] -= correction * normal[i];
                    CreateArrow();
                    lastViewClick = false;
                    popup.ShowValue(0, "偏移 · 拖箭头或点数值", true);
                }
                uint foreground;
                GetWindowThreadProcessId(GetForegroundWindow(), out foreground);
                if (reference == null || foreground != processId || !IsWindowEnabled(owner.Handle))
                {
                    popup.Hide();
                    return;
                }
                PositionPopup();
                if (!popup.Visible) popup.Show(owner);
            }
            catch (COMException) { Reset(true); }
            catch (InvalidComObjectException) { Reset(true); document = null; }
            catch (Exception exception)
            {
                // A timer exception would otherwise raise a modal .NET dialog and disable SolidWorks.
                Reset(true);
                try
                {
                    string directory = Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
                    File.WriteAllText(Path.Combine(directory, "controller-error.txt"), exception.ToString());
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }

        private void CreateArrow()
        {
            RemoveArrow();
            ModelView view = (ModelView)document.ActiveView;
            double[] unit = (double[])((MathPoint)((MathPoint)math.CreatePoint(new double[] { origin[0] + normal[0] * .001,
                origin[1] + normal[1] * .001, origin[2] + normal[2] * .001 })).MultiplyTransform(view.Transform)).ArrayData;
            double[] basePoint = (double[])((MathPoint)((MathPoint)math.CreatePoint(origin)).MultiplyTransform(view.Transform)).ArrayData;
            double pixelsPerMillimeter = Math.Sqrt(Math.Pow(unit[0] - basePoint[0], 2) + Math.Pow(unit[1] - basePoint[1], 2));
            arrowLength = Math.Min(.05, Math.Max(.001, 90 / Math.Max(1, pixelsPerMillimeter) * .001));
            handler = new PenArrowHandler { Begin = BeginDrag, Change = DragValue, Finish = EndDrag, Tap = TapArrow };
            manipulator = ((ModelViewManager)document.ModelViewManager).CreateManipulator(1, handler);
            if (manipulator == null) throw new COMException("无法建立推拉箭头");
            manipulator.Name = "SwPenFaceOffset";
            arrow = (DragArrowManipulator)manipulator.GetSpecificManipulator();
            arrow.Origin = (MathPoint)math.CreatePoint(origin);
            arrow.Direction = (MathVector)math.CreateVector(normal);
            arrow.Length = arrowLength;
            arrow.FixedLength = false;
            arrow.AllowFlip = true;
            arrow.ShowRuler = false;
            arrow.ShowOppositeDirection = false;
            manipulator.Show(document);
            arrow.Update();
        }

        private void BeginDrag()
        {
            if (disposed || panel.IsBusy || arrow == null) return;
            lastViewClick = false;
            dragging = true;
            pending = applied;
            popup.ShowValue(applied, "偏移 · 松手应用并实测", true);
        }

        private void DragValue(double length)
        {
            if (disposed || panel.IsBusy || arrow == null || !SameDocument()) return;
            dragging = true;
            double[] direction = (double[])arrow.Direction.ArrayData;
            double sign = 0;
            for (int i = 0; i < 3; i++) sign += direction[i] * normal[i];
            pending = applied + (length * (sign < 0 ? -1 : 1) - arrowLength) * 1000;
            popup.ShowValue(pending, "偏移 · 松手应用并实测", true);
            PositionPopup();
        }

        private void Defer(Action action)
        {
            int captured = epoch;
            if (!disposed && panel.IsHandleCreated) panel.BeginInvoke(new Action(delegate {
                if (!disposed && captured == epoch) action();
            }));
        }

        private void EndDrag()
        {
            double value = pending;
            Defer(delegate { dragging = false; Commit(value); });
        }

        private void TapArrow()
        {
            Defer(delegate {
                dragging = false;
                lastViewClick = false;
                if (!SameDocument() || panel.IsBusy) return;
                SelectBoundFace();
                popup.OpenEditor();
            });
        }

        private void ApplyText(string text)
        {
            double value;
            if ((!Double.TryParse(text.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out value)
                && !Double.TryParse(text.Trim(), NumberStyles.Float, CultureInfo.CurrentCulture, out value))
                || Double.IsNaN(value) || Double.IsInfinity(value) || Math.Abs(value) <= .000001)
            {
                popup.SetMessage("请输入非零有限毫米数；负数向内。");
                return;
            }
            Commit(value);
        }

        private Face2 BoundFace()
        {
            int error;
            Face2 face = document.Extension.GetObjectByPersistReference3(Convert.FromBase64String(reference), out error) as Face2;
            return error == 0 ? face : null;
        }

        private bool SelectBoundFace()
        {
            Face2 face = BoundFace();
            if (face == null) return false;
            internalSelection = true;
            try { return ((Entity)face).Select4(false, null); }
            finally { internalSelection = false; }
        }

        private Dictionary<string, object> Expected()
        {
            return new Dictionary<string, object> {
                { "title", document.GetTitle() }, { "path", document.GetPathName() },
                { "configuration", configuration }, { "model_stamp", stamp }, { "face_reference", reference }
            };
        }

        private void Commit(double value)
        {
            if (reference == null || panel.IsBusy || Double.IsNaN(value) || Double.IsInfinity(value)) return;
            lastViewClick = false;
            try
            {
                Face2 selected;
                if (!SameDocument() || document.GetUpdateStamp() != stamp || SelectionKey(out selected) != reference)
                { Reset(true); return; }
                if (Math.Abs(value) <= .000001 || Math.Abs(value - applied) <= .000001)
                {
                    CreateArrow();
                    popup.ShowValue(applied, "偏移 · 点数值精确输入", true);
                    return;
                }
                RemoveArrow();
                if (!SelectBoundFace()) { Reset(true); return; }
                operation = committed ? "direct_apply" : "direct_create";
                operationEpoch = epoch;
                stale = false;
                if (!panel.Run(operation, value.ToString("G15", CultureInfo.InvariantCulture), Expected())) operation = null;
            }
            catch (COMException) { Reset(true); }
        }

        private void OperationStarted()
        {
            if (operation == null) { Reset(false); return; }
            popup.SetBusy(true);
            popup.SetMessage("正在更新并实测…");
        }

        private void OperationFinished(string command, Dictionary<string, object> result)
        {
            popup.SetBusy(false);
            if (command != operation || operation == null) { Reset(false); return; }
            operation = null;
            try
            {
                if (stale || operationEpoch != epoch || !SameDocument()) { Reset(true); return; }
                bool ok = result.ContainsKey("ok") && Convert.ToBoolean(result["ok"]);
                if (!ok || !result.ContainsKey("signed_distance_mm"))
                {
                    blockedSelection = reference;
                    Reset(true);
                    return;
                }
                double next = Convert.ToDouble(result["signed_distance_mm"]);
                for (int i = 0; i < 3; i++) origin[i] += normal[i] * (next - applied) * .001;
                applied = pending = next;
                committed = true;
                reference = Convert.ToString(result["face_reference"]);
                stamp = Convert.ToInt32(result["model_stamp"]);
                if (document.GetUpdateStamp() != stamp || !SelectBoundFace()) { Reset(true); return; }
                CreateArrow();
                popup.ShowValue(applied, "位移实测 " + applied.ToString("0.###", CultureInfo.InvariantCulture) + " mm", true);
            }
            catch (COMException) { Reset(true); }
            catch (InvalidComObjectException) { Reset(true); document = null; }
        }

        private void PositionPopup()
        {
            if (origin == null || document == null || disposed) return;
            try
            {
                ModelView view = document.ActiveView as ModelView;
                if (view == null) return;
                double[] point = (double[])((MathPoint)((MathPoint)math.CreatePoint(origin)).MultiplyTransform(view.Transform)).ArrayData;
                IntPtr hwnd = new IntPtr(view.GetViewHWndx64());
                Point location = new Point((int)point[0], (int)point[1]);
                ClientToScreen(hwnd, ref location);
                WindowRect rect;
                if (!GetWindowRect(hwnd, out rect)) return;
                Rectangle bounds = Rectangle.Intersect(Rectangle.FromLTRB(rect.Left, rect.Top, rect.Right, rect.Bottom), Screen.FromHandle(hwnd).WorkingArea);
                int x = location.X + 32, y = location.Y + 36;
                if (x + popup.Width > bounds.Right) x = location.X - popup.Width - 24;
                if (y + popup.Height > bounds.Bottom) y = bounds.Bottom - popup.Height;
                popup.Location = new Point(Math.Max(bounds.Left, x), Math.Max(bounds.Top, y));
            }
            catch (COMException) { }
        }

        private bool ClickOnSubject(Face2 face)
        {
            if (face == null) return true;
            try
            {
                ModelView view = document.ActiveView as ModelView;
                if (view == null) return true;
                MathTransform transform = view.Transform;
                double[] box = (double[])face.GetBox();
                double left = double.MaxValue, top = double.MaxValue, right = double.MinValue, bottom = double.MinValue;
                for (int i = 0; i < 8; i++)
                {
                    double[] corner = { box[(i & 1) == 0 ? 0 : 3], box[(i & 2) == 0 ? 1 : 4], box[(i & 4) == 0 ? 2 : 5] };
                    double[] p = (double[])((MathPoint)((MathPoint)math.CreatePoint(corner)).MultiplyTransform(transform)).ArrayData;
                    left = Math.Min(left, p[0]); right = Math.Max(right, p[0]);
                    top = Math.Min(top, p[1]); bottom = Math.Max(bottom, p[1]);
                }
                const int margin = 24;
                if (lastClick.X >= left - margin && lastClick.X <= right + margin
                    && lastClick.Y >= top - margin && lastClick.Y <= bottom + margin) return true;
                double[] start = (double[])((MathPoint)((MathPoint)math.CreatePoint(origin)).MultiplyTransform(transform)).ArrayData;
                double[] end = (double[])((MathPoint)((MathPoint)math.CreatePoint(new double[] {
                    origin[0] + normal[0] * arrowLength, origin[1] + normal[1] * arrowLength, origin[2] + normal[2] * arrowLength
                })).MultiplyTransform(transform)).ArrayData;
                double dx = end[0] - start[0], dy = end[1] - start[1];
                double length = Math.Sqrt(dx * dx + dy * dy);
                if (length > .001) { end[0] += dx / length * 30; end[1] += dy / length * 30; }
                double sx = end[0] - start[0], sy = end[1] - start[1];
                double t = ((lastClick.X - start[0]) * sx + (lastClick.Y - start[1]) * sy) / (sx * sx + sy * sy);
                t = Math.Max(0, Math.Min(1, t));
                double px = start[0] + t * sx - lastClick.X, py = start[1] + t * sy - lastClick.Y;
                return px * px + py * py <= 26 * 26;
            }
            catch (COMException) { return true; }
            catch (InvalidComObjectException) { return true; }
        }

        private void Dismiss()
        {
            blockedSelection = reference;
            Reset(true);
            if (document != null)
            {
                internalSelection = true;
                try { document.ClearSelection2(true); }
                catch (COMException) { }
                finally { internalSelection = false; }
            }
        }

        public void Dispose()
        {
            disposed = true;
            timer.Stop();
            timer.Dispose();
            Reset(false);
            Observe(null);
            panel.OperationStarted -= OperationStarted;
            panel.OperationFinished -= OperationFinished;
            popup.Dispose();
        }
    }
}
