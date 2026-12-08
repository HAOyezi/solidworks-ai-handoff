using System;
using System.Drawing;
using System.Globalization;
using System.Windows.Forms;

namespace SwPen
{
    public sealed class PenContextBar : Form
    {
        private readonly Action<string> applyAction;
        private readonly Action dismissAction;
        private readonly Button label;
        private readonly TextBox distance;
        private readonly Button keyboard;
        private readonly Button confirm;
        private readonly Button cancel;
        private readonly Label status;
        private readonly Panel keypad;
        private bool editing;
        private bool expanded;
        private bool busy;
        private bool replaceOnType;
        private bool signPending;
        private double value;
        private readonly int scale;

        public PenContextBar(Action<string> apply, Action dismiss)
        {
            applyAction = apply;
            dismissAction = dismiss;
            Name = "SwPenContextBar";
            Text = "笔旁推拉";
            Font = new Font("Microsoft YaHei UI", 11F);
            BackColor = Color.FromArgb(246, 248, 251);
            ForeColor = Color.FromArgb(35, 45, 62);
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            StartPosition = FormStartPosition.Manual;
            KeyPreview = true;
            using (Graphics graphics = CreateGraphics()) scale = Math.Max(100, (int)graphics.DpiX * 100 / 96);
            label = Button("OffsetLabel", "0 mm", delegate { OpenEditor(); });
            label.Font = new Font(Font.FontFamily, 15F);
            label.AccessibleName = "偏移距离标签";
            distance = new TextBox { Name = "ContextDistance", Font = new Font(Font.FontFamily, 19F),
                BorderStyle = BorderStyle.FixedSingle, HideSelection = false, AccessibleName = "偏移毫米，正数向外，负数向内" };
            Controls.Add(distance);
            keyboard = Button("NumericKeys", "数字键盘", delegate { expanded = !expanded; Arrange(); });
            confirm = Button("ContextApply", "确定", Apply);
            confirm.AccessibleName = "确认偏移距离";
            confirm.BackColor = Color.FromArgb(32, 108, 218);
            confirm.ForeColor = Color.White;
            cancel = Button("CancelInput", "取消输入", CloseEditor);
            status = new Label { Name = "ContextStatus", AutoSize = false, Text = "偏移 · 点数值精确输入", UseMnemonic = false };
            Controls.Add(status);
            keypad = new Panel { Name = "ContextKeypad" };
            Controls.Add(keypad);
            string[] keys = { "7", "8", "9", "4", "5", "6", "1", "2", "3", "±", "0", ".", "退格" };
            for (int i = 0; i < keys.Length; i++)
            {
                string text = keys[i];
                Button key = Button("Key" + i, text, delegate { Insert(text); });
                keypad.Controls.Add(key);
                int row = i / 3, col = i % 3;
                key.SetBounds(P(col * 98), P(row * 58), P(i == 12 ? 286 : 90), P(50));
            }
            Arrange();
        }

        private int P(int number) { return number * scale / 100; }
        public bool Editing { get { return editing; } }
        protected override bool ShowWithoutActivation { get { return true; } }

        private Button Button(string name, string text, Action action)
        {
            Button button = new Button { Name = name, Text = text, FlatStyle = FlatStyle.Flat,
                BackColor = Color.White, UseMnemonic = false, TabStop = true };
            button.FlatAppearance.BorderColor = Color.FromArgb(214, 222, 233);
            button.Click += delegate { if (!busy) action(); };
            Controls.Add(button);
            return button;
        }

        public void ShowValue(double offset, string message, bool collapse)
        {
            value = offset;
            label.Text = offset.ToString("0.###", CultureInfo.InvariantCulture) + " mm";
            if (collapse) editing = expanded = false;
            if (!editing) distance.Text = offset.ToString("G12", CultureInfo.InvariantCulture);
            status.Text = message;
            Arrange();
        }

        public void OpenEditor()
        {
            if (busy) return;
            editing = true;
            replaceOnType = true;
            signPending = false;
            distance.Text = value.ToString("G12", CultureInfo.InvariantCulture);
            status.Text = "偏移毫米 · 正数向外，负数向内";
            Arrange();
            Activate();
            distance.Focus();
            distance.SelectAll();
        }

        public void SetBusy(bool state)
        {
            busy = state;
            label.Enabled = distance.Enabled = keyboard.Enabled = confirm.Enabled = cancel.Enabled = keypad.Enabled = !state;
        }

        public void SetMessage(string text) { status.Text = text; Arrange(); }

        private void CloseEditor()
        {
            editing = expanded = false;
            replaceOnType = signPending = false;
            distance.Text = value.ToString("G12", CultureInfo.InvariantCulture);
            status.Text = "偏移 · 点数值精确输入";
            Arrange();
        }

        private void Apply() { if (editing && !busy) applyAction(distance.Text); }

        private void Insert(string text)
        {
            if (text == "±")
            {
                distance.Text = distance.Text.StartsWith("-", StringComparison.Ordinal) ? distance.Text.Substring(1) : "-" + distance.Text;
                distance.SelectionStart = distance.Text.Length;
                if (replaceOnType) signPending = !signPending;
            }
            else if (text == "退格")
            {
                if (replaceOnType) { distance.Text = ""; replaceOnType = signPending = false; }
                else if (distance.SelectionLength > 0) distance.SelectedText = "";
                else if (distance.SelectionStart > 0)
                {
                    int index = distance.SelectionStart - 1;
                    distance.Select(index, 1);
                    distance.SelectedText = "";
                }
            }
            else if (replaceOnType)
            {
                // The popup never takes keyboard focus, so SelectAll cannot survive the
                // next tap; the first digit replaces the prefilled value outright.
                distance.Text = (signPending ? "-" : "") + (text == "." ? "0." : text);
                distance.SelectionStart = distance.Text.Length;
                replaceOnType = signPending = false;
            }
            else
            {
                string remaining = distance.Text.Remove(distance.SelectionStart, distance.SelectionLength);
                if (text != "." || !remaining.Contains(".")) distance.SelectedText = text;
            }
            distance.Focus();
        }

        private void Arrange()
        {
            label.Visible = !editing;
            distance.Visible = keyboard.Visible = confirm.Visible = cancel.Visible = editing;
            keypad.Visible = editing && expanded;
            int width = editing ? 306 : 210;
            label.SetBounds(P(8), P(8), P(width - 16), P(50));
            int y = 66;
            if (editing)
            {
                distance.SetBounds(P(10), P(10), P(206), P(48));
                confirm.SetBounds(P(224), P(10), P(72), P(48));
                keyboard.SetBounds(P(10), P(y), P(166), P(50));
                cancel.SetBounds(P(184), P(y), P(112), P(50));
                y += 58;
                if (expanded) { keypad.SetBounds(P(10), P(y), P(286), P(282)); y += 290; }
            }
            status.SetBounds(P(10), P(y), P(width - 20), P(editing ? 58 : 44));
            ClientSize = new Size(P(width), P(y + (editing ? 68 : 54)));
        }

        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            if (keyData == Keys.Enter) { Apply(); return true; }
            if (keyData == Keys.Escape)
            {
                if (editing) CloseEditor(); else dismissAction();
                return true;
            }
            return base.ProcessCmdKey(ref msg, keyData);
        }
    }
}
