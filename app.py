import os
import json
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path
from PIL import Image, ImageTk, ImageOps
from core import BASE, Trash, scan
from similarity import scan_similar, distance, similarity_score


def size(n):
    return f'{n / 1024 / 1024:.2f} MB' if n >= 1024 * 1024 else f'{n / 1024:.1f} KB'


class App:
    def __init__(self, root, settings_path=None):
        self.root = root
        self.settings_path = Path(settings_path) if settings_path is not None else BASE / 'settings.json'
        try:
            settings = json.loads(self.settings_path.read_text(encoding='utf-8'))
            self.settings = settings if isinstance(settings, dict) else {}
        except (OSError, ValueError):
            self.settings = {}
        self.trash = Trash()
        self.groups, self.rows, self.checked = {}, {}, set()
        self.result_mode, self.records, self.result_threshold = 'exact', {}, 6
        self.events = queue.Queue()
        self.cancel = threading.Event()
        self.busy = False
        root.title('PicDeSame · 图片去重')
        root.geometry('1220x780')
        root.minsize(960, 640)
        style = ttk.Style()
        style.theme_use('clam')
        style.configure('.', font=('Microsoft YaHei UI', 10))
        style.configure('Treeview', rowheight=32)
        style.configure('Title.TLabel', font=('Microsoft YaHei UI', 23, 'bold'))
        outer = ttk.Frame(root, padding=22)
        outer.pack(fill='both', expand=True)
        ttk.Label(outer, text='PicDeSame  图片去重', style='Title.TLabel').pack(anchor='w')
        ttk.Label(outer, text='精确文件去重 / pHash 相似图片去重 · 手动确认 · 回收站可恢复', foreground='#64748b').pack(anchor='w', pady=(3, 16))
        bar = ttk.Frame(outer)
        bar.pack(fill='x')
        last_folder = self.settings.get('last_folder')
        self.folder = tk.StringVar(value=last_folder if isinstance(last_folder, str) and last_folder else str(BASE / 'Fate'))
        ttk.Entry(bar, textvariable=self.folder).pack(side='left', fill='x', expand=True)
        self.controls = []
        self.button(bar, '选择文件夹', self.choose)
        self.button(bar, '开始扫描', self.start)
        ttk.Button(bar, text='取消扫描', command=self.cancel.set).pack(side='left', padx=4)
        modes = ttk.Frame(outer)
        modes.pack(fill='x', pady=(10, 0))
        self.mode = tk.StringVar(value='exact')
        for label, value in [('功能一：完全相同（SHA-256）', 'exact'), ('功能二：相似图片（pHash）', 'similar')]:
            radio = ttk.Radiobutton(modes, text=label, variable=self.mode, value=value)
            radio.pack(side='left', padx=(0, 15))
            self.controls.append(radio)
        ttk.Label(modes, text='最大距离：').pack(side='left')
        self.threshold = tk.StringVar(value='6')
        spin = ttk.Spinbox(modes, from_=0, to=64, width=4, textvariable=self.threshold)
        spin.pack(side='left')
        self.controls.append(spin)
        ttk.Label(modes, text='  越小越严格，默认 6；修改后重新扫描').pack(side='left')
        self.status = tk.StringVar(value='请选择文件夹。扫描包含子文件夹和所有文件类型；只识别内容完全相同的文件。')
        ttk.Label(outer, textvariable=self.status, wraplength=1120).pack(anchor='w', pady=12)
        self.progress = ttk.Progressbar(outer, mode='indeterminate')
        self.progress.pack(fill='x', pady=(0, 10))
        self.tabs = ttk.Notebook(outer)
        self.tabs.pack(fill='both', expand=True)
        dup, binpage = ttk.Frame(self.tabs, padding=10), ttk.Frame(self.tabs, padding=10)
        self.tabs.add(dup, text='  重复文件  ')
        self.tabs.add(binpage, text='  软件回收站  ')
        actions = ttk.Frame(dup)
        actions.pack(fill='x', pady=(0, 8))
        self.button(actions, '勾选建议副本（保留参考图）', self.select_extras)
        self.button(actions, '取消全部勾选', self.clear)
        self.button(actions, '将勾选文件移入回收站', self.move)
        self.selection = tk.StringVar(value='已勾选 0 个文件')
        ttk.Label(dup, textvariable=self.selection).pack(anchor='w', pady=(0, 8))
        self.result_hint = tk.StringVar(value='当前结果：完全相同的文件。')
        ttk.Label(dup, textvariable=self.result_hint, wraplength=1100).pack(anchor='w', pady=(0, 6))
        split = ttk.Panedwindow(dup, orient='horizontal')
        self.split = split
        self.preview_mode = 'exact'
        self.exact_sash = None
        self.preview_images = []
        self.resize_job = None
        self.zoom_overlay = None
        self.zoom_source = None
        self.zoom_photo = None
        self.zoom_resize_job = None
        root.bind('<Escape>', self.close_zoom)
        split.pack(fill='both', expand=True)
        left, right = ttk.Frame(split), ttk.Frame(split, padding=12)
        split.add(left, weight=3)
        split.add(right, weight=2)
        self.left_pane, self.right_pane = left, right
        self.tree = self.make_tree(left, ('pick', 'name', 'size', 'similarity'), ('勾选', '文件名 / 重复组', '大小', '组内相似度'), (55, 300, 90, 165))
        self.tree.bind('<Button-1>', self.toggle)
        self.tree.bind('<space>', self.toggle_key)
        self.tree.bind('<<TreeviewSelect>>', self.preview)
        self.exact_preview = ttk.Frame(right)
        self.exact_preview.pack(fill='both', expand=True)
        self.preview_label = ttk.Label(self.exact_preview, text='选择文件查看图片预览', anchor='center')
        self.preview_label.pack(fill='both', expand=True)
        self.reference_label = ttk.Label(self.exact_preview, anchor='center')
        self.reference_label.pack(fill='both', expand=True)
        self.reference_text = tk.StringVar()
        ttk.Label(self.exact_preview, textvariable=self.reference_text, wraplength=360).pack(fill='x')
        self.details = tk.StringVar()
        ttk.Label(self.exact_preview, textvariable=self.details, wraplength=360).pack(fill='x', pady=10)
        self.button(self.exact_preview, '打开所在文件夹', self.reveal)
        self.similar_preview = ttk.Frame(right)
        self.similar_preview.rowconfigure(0, weight=1)
        self.similar_preview.columnconfigure(0, weight=1)
        gallery = ttk.Frame(self.similar_preview)
        gallery.grid(row=0, column=0, sticky='nsew')
        gallery.rowconfigure(0, weight=1)
        gallery.columnconfigure(0, weight=1)
        self.gallery_view = tk.Canvas(gallery, highlightthickness=0, width=1, height=1)
        self.gallery_view.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(gallery, orient='vertical', command=self.gallery_view.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.gallery_view.configure(yscrollcommand=scrollbar.set)
        self.gallery_body = ttk.Frame(self.gallery_view)
        self.gallery_window = self.gallery_view.create_window(0, 0, window=self.gallery_body, anchor='nw')
        self.gallery_view.bind('<Configure>', self.layout_gallery)
        self.gallery_body.bind('<Configure>', lambda event: self.gallery_view.configure(scrollregion=self.gallery_view.bbox('all')))
        self.gallery_view.bind('<MouseWheel>', self.scroll_gallery)
        self.gallery_cards, self.gallery_photos = [], []
        self.similar_canvases, self.similar_paths, self.similar_info = [], [], []
        self.similar_score = tk.StringVar(value='选择文件或组标题查看整组图片')
        ttk.Label(self.similar_preview, textvariable=self.similar_score, anchor='center').grid(row=1, column=0, sticky='ew', pady=8)
        similar_actions = ttk.Frame(self.similar_preview)
        similar_actions.grid(row=2, column=0, sticky='ew')
        self.button(similar_actions, '打开所在文件夹', self.reveal)
        ttk.Label(binpage, text='这是软件自己的回收站。恢复会放回原路径；永久删除后无法通过本软件恢复。').pack(anchor='w', pady=(0, 10))
        binbar = ttk.Frame(binpage)
        binbar.pack(fill='x', pady=(0, 10))
        self.button(binbar, '全选', self.select_all_bin)
        self.button(binbar, '恢复选中文件', lambda: self.bin_action(False))
        self.button(binbar, '永久删除选中文件', lambda: self.bin_action(True))
        self.button(binbar, '刷新', self.refresh_bin)
        self.bin_tree = self.make_tree(binpage, ('name', 'path', 'date'), ('文件名', '原始路径', '移入时间'), (200, 550, 180))
        self.refresh_bin()
        root.after(100, self.poll)
        root.protocol('WM_DELETE_WINDOW', self.close)

    def button(self, parent, text, command):
        b = ttk.Button(parent, text=text, command=command)
        b.pack(side='left', padx=(0, 8))
        self.controls.append(b)

    def make_tree(self, parent, columns, labels, widths):
        frame = ttk.Frame(parent)
        frame.pack(fill='both', expand=True)
        t = ttk.Treeview(frame, columns=columns, show='headings', selectmode='extended')
        for col, label, width in zip(columns, labels, widths):
            t.heading(col, text=label)
            t.column(col, width=width, minwidth=45)
        v = ttk.Scrollbar(frame, orient='vertical', command=t.yview)
        h = ttk.Scrollbar(frame, orient='horizontal', command=t.xview)
        t.configure(yscrollcommand=v.set, xscrollcommand=h.set)
        t.grid(row=0, column=0, sticky='nsew')
        v.grid(row=0, column=1, sticky='ns')
        h.grid(row=1, column=0, sticky='ew')
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        t.tag_configure('group', background='#dce8f5', foreground='#174273')
        return t

    def choose(self):
        initial = self.folder.get()
        folder = filedialog.askdirectory(initialdir=initial if Path(initial).is_dir() else str(BASE))
        if folder:
            self.folder.set(folder)
            self.remember_folder()

    def remember_folder(self):
        folder = self.folder.get().strip()
        try:
            if not folder or not Path(folder).is_dir():
                return
            folder = str(Path(folder).resolve())
            if self.settings.get('last_folder') == folder:
                return
            updated = dict(self.settings, last_folder=folder)
            temporary = self.settings_path.with_suffix('.json.tmp')
            temporary.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding='utf-8')
            temporary.replace(self.settings_path)
            self.settings = updated
        except (OSError, ValueError) as error:
            messagebox.showwarning('无法保存上次路径', f'本次仍可使用所选文件夹，但无法记住路径：\n{error}')

    def run(self, work, done):
        if self.busy:
            return
        self.busy = True
        self.done = done
        for b in self.controls:
            b.state(['disabled'])
        self.progress.start(12)
        def worker():
            try:
                self.events.put(('done', work()))
            except Exception as e:
                self.events.put(('error', str(e)))
        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == 'progress':
                    self.status.set(data)
                else:
                    self.busy = False
                    self.progress.stop()
                    for b in self.controls:
                        b.state(['!disabled'])
                    if kind == 'error':
                        self.status.set('操作失败：' + data)
                        messagebox.showerror('操作失败', data)
                    else:
                        self.done(data)
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def start(self):
        folder = self.folder.get()
        self.remember_folder()
        mode = self.mode.get()
        try:
            threshold = int(self.threshold.get())
            if not 0 <= threshold <= 64:
                raise ValueError()
        except ValueError:
            messagebox.showwarning('阈值无效', '最大距离请输入 0 到 64 的整数。')
            return
        self.cancel.clear()
        self.status.set('正在扫描并计算图片 pHash…' if mode == 'similar' else '正在扫描并计算 SHA-256，请稍候…')
        if mode == 'similar':
            self.run(lambda: scan_similar(folder, self.trash.root, threshold,
                         lambda n, p: self.events.put(('progress', p)),
                         self.cancel.is_set), lambda result: self.scanned_similar(result, threshold))
            return
        self.run(lambda: scan(folder, self.trash.root,
                              lambda n, p: self.events.put(('progress', f'已计算 {n} 个文件 · {Path(p).name}')),
                              self.cancel.is_set), self.scanned)

    def scanned(self, result):
        self.result_mode, self.records = 'exact', {}
        self.result_hint.set('当前结果：完全相同的文件（SHA-256）。')
        self.groups, errors, count, cancelled = result
        self.populate()
        extra = sum(len(p) - 1 for p in self.groups.values())
        self.status.set(f'{"扫描已取消" if cancelled else "扫描完成"} · 已扫描 {count} 个文件 · {len(self.groups)} 组重复 · 可移走 {extra} 份副本 · {len(errors)} 个错误')
        self.show_errors(errors)

    def scanned_similar(self, result, threshold):
        self.groups, self.records, errors, count, skipped, cancelled = result
        self.result_mode, self.result_threshold = 'similar', threshold
        self.result_hint.set(f'当前结果：pHash 相似候选，最大距离 {threshold}，组内按大小降序。SHA-256 完全相同标为 200%；否则按 pHash 显示 0–100%。组内显示两两比较的范围，同组可能由相似关系串联；动画只比较第一帧。')
        self.populate()
        self.status.set(f'{"扫描已取消" if cancelled else "扫描完成"} · {count} 张图片 · {len(self.groups)} 组相似候选 · 跳过 {skipped} 个非图片文件 · {len(errors)} 个错误')
        self.show_errors(errors)

    def show_errors(self, errors):
        if errors:
            log = BASE / 'scan-errors.txt'
            log.write_text('\n'.join(errors), encoding='utf-8')
            messagebox.showwarning('部分文件未能扫描', '\n'.join(errors[:5]) + f'\n\n完整记录：{log}')

    def populate(self):
        self.close_zoom()
        self.apply_preview_layout()
        self.clear_gallery()
        self.group_rows = {}
        self.preview_images = []
        for canvas, path, info in zip(self.similar_canvases, self.similar_paths, self.similar_info):
            canvas.delete('all')
            path.set('')
            info.set('')
        self.similar_score.set('选择文件或组标题查看整组图片')
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        self.checked.clear()
        self.details.set('')
        self.preview_label.configure(image='', text='选择文件查看图片预览')
        self.reference_label.configure(image='', text='')
        self.reference_text.set('')
        for i, (sha, paths) in enumerate(self.groups.items(), 1):
            similarity_text = ''
            if self.result_mode == 'similar':
                paths.sort(key=lambda p: (-self.records[p]['size'], p.casefold(), p))
                low, high = 200.0, 0.0
                for index, path in enumerate(paths):
                    for other in paths[:index]:
                        score = similarity_score(self.records[path], self.records[other])
                        low, high = min(low, score), max(high, score)
                similarity_text = f'{low:.2f}%' if low == high else f'{low:.2f}%–{high:.2f}%'
            label = '张相似候选' if self.result_mode == 'similar' else '个相同文件'
            group_row = self.tree.insert('', 'end', values=('', f'第 {i} 组 · {len(paths)} {label}', '', similarity_text), tags=('group',))
            self.group_rows[group_row] = sha
            for path in paths:
                try:
                    n = Path(path).stat().st_size
                except OSError:
                    n = 0
                row = self.tree.insert('', 'end', values=('☐', Path(path).name, size(n)))
                self.rows[row] = (path, sha, n)
        self.update_checks()

    def update_checks(self):
        for row in self.rows:
            self.tree.set(row, 'pick', '☑' if row in self.checked else '☐')
        self.selection.set(f'已勾选 {len(self.checked)} 个文件 · {size(sum(self.rows[r][2] for r in self.checked))}')

    def toggle(self, event):
        if not self.busy and self.tree.identify_column(event.x) == '#1':
            row = self.tree.identify_row(event.y)
            self.flip(row)

    def toggle_key(self, event):
        if not self.busy:
            self.flip(self.tree.focus())
        return 'break'

    def flip(self, row):
        if row in self.rows:
            self.checked.symmetric_difference_update({row})
            self.update_checks()

    def select_extras(self):
        if self.result_mode == 'similar':
            # Keep enough reference images that every selected candidate has a direct match.
            self.checked.clear()
            for paths in self.groups.values():
                kept = []
                for path in paths:
                    if any(distance(self.records[path]['phash'], self.records[p]['phash']) <= self.result_threshold for p in kept):
                        self.checked.update(r for r, (p, _, _) in self.rows.items() if p == path)
                    else:
                        kept.append(path)
            self.update_checks()
            return
        seen = set()
        self.checked.clear()
        for row, (_, sha, _) in self.rows.items():
            if sha in seen:
                self.checked.add(row)
            seen.add(sha)
        self.update_checks()

    def clear(self):
        self.checked.clear()
        self.update_checks()

    def preview(self, event=None):
        selection = self.tree.selection()
        if not selection:
            return
        row = selection[0]
        if row not in self.rows:
            if self.result_mode == 'similar' and row in getattr(self, 'group_rows', {}):
                key = self.group_rows[row]
                self.close_zoom()
                self.show_gallery(self.groups[key], self.groups[key][0])
            return
        self.close_zoom()
        path, sha, n = self.rows[selection[0]]
        if self.result_mode == 'similar':
            self.show_gallery(self.groups[sha], path)
            return
        self.details.set(f'{path}\n\n{size(n)}\nSHA-256: {sha}')
        self.reference_label.configure(image='', text='')
        self.reference_text.set('')
        try:
            with Image.open(path) as source:
                source.thumbnail((400, 300))
                im = ImageOps.exif_transpose(source).convert('RGB')
                self.photo = ImageTk.PhotoImage(im)
            self.preview_label.configure(image=self.photo, text='')
        except Exception:
            self.preview_label.configure(image='', text='此文件无法预览，仍可按哈希比对')

    def clear_gallery(self):
        if self.resize_job is not None:
            self.root.after_cancel(self.resize_job)
            self.resize_job = None
        for card in self.gallery_cards:
            card.destroy()
        self.gallery_cards, self.gallery_photos, self.preview_images = [], [], []
        self.similar_canvases, self.similar_paths, self.similar_info = [], [], []
        self.gallery_view.yview_moveto(0)

    def show_gallery(self, paths, selected):
        self.clear_gallery()
        self.similar_score.set(f'本组共 {len(paths)} 张 · 按文件大小降序 · 左键放大，右键恢复 · 可滚动查看')
        for index, path in enumerate(paths):
            record = self.records[path]
            card = ttk.Frame(self.gallery_body, padding=(4, 4))
            card.columnconfigure(0, weight=1)
            title = '当前图片' if path == selected else f'与当前图片相似度 {similarity_score(record, self.records[selected]):.2f}%'
            heading = ttk.Label(card, text=f'{index + 1}. {title}', anchor='center')
            heading.grid(row=0, column=0, sticky='ew', pady=(0, 6))
            canvas = tk.Canvas(card, background='#e8edf3', highlightthickness=2,
                               highlightbackground='#3478b8' if path == selected else '#e8edf3', width=1, height=280)
            canvas.grid(row=1, column=0, sticky='nsew')
            canvas.bind('<Configure>', self.schedule_preview_resize)
            canvas.tag_bind('preview_image', '<Button-1>', lambda event, i=index: self.open_zoom(i))
            canvas.tag_bind('preview_image', '<Enter>', lambda event: event.widget.configure(cursor='hand2'))
            canvas.tag_bind('preview_image', '<Leave>', lambda event: event.widget.configure(cursor=''))
            info = tk.StringVar(value=f'{record["dimensions"][0]} × {record["dimensions"][1]} · {size(record["size"])}')
            path_var = tk.StringVar(value=path)
            label = ttk.Label(card, textvariable=info, anchor='center')
            label.grid(row=2, column=0, sticky='ew', pady=5)
            entry = ttk.Entry(card, textvariable=path_var, state='readonly', width=1)
            entry.grid(row=3, column=0, sticky='ew')
            for widget in (card, heading, canvas, label, entry):
                widget.bind('<MouseWheel>', self.scroll_gallery)
            self.gallery_cards.append(card)
            self.similar_canvases.append(canvas)
            self.similar_paths.append(path_var)
            self.similar_info.append(info)
            try:
                with Image.open(path) as source:
                    im = ImageOps.exif_transpose(source)
                    im.thumbnail((1000, 1000))
                    self.preview_images.append(im.convert('RGB'))
            except Exception:
                self.preview_images.append(None)
        self.layout_gallery()
        self.root.update_idletasks()
        self.render_similar_preview()

    def scroll_gallery(self, event):
        if self.gallery_body.winfo_height() > self.gallery_view.winfo_height():
            self.gallery_view.yview_scroll(-1 if event.delta > 0 else 1, 'units')
        return 'break'

    def layout_gallery(self, event=None):
        width = max(1, self.gallery_view.winfo_width())
        self.gallery_view.itemconfigure(self.gallery_window, width=width)
        columns = min(max(1, len(self.gallery_cards)), max(2, min(4, width // 260)))
        for col in range(4):
            self.gallery_body.columnconfigure(col, weight=1 if col < columns else 0,
                                              uniform='gallery' if col < columns else '')
        height = max(240, self.gallery_view.winfo_height() - 100)
        for index, card in enumerate(self.gallery_cards):
            card.grid(row=index // columns, column=index % columns, sticky='nsew')
            self.similar_canvases[index].configure(height=height)
        self.gallery_view.configure(scrollregion=self.gallery_view.bbox('all'))
        self.schedule_preview_resize()

    def reveal(self):
        selection = self.tree.selection()
        if selection and selection[0] in self.rows:
            os.startfile(str(Path(self.rows[selection[0]][0]).parent))

    def apply_preview_layout(self):
        if self.preview_mode == self.result_mode:
            return
        self.root.update_idletasks()
        if self.result_mode == 'similar':
            self.exact_sash = self.split.sashpos(0)
            self.exact_preview.pack_forget()
            self.similar_preview.pack(fill='both', expand=True)
            self.split.pane(self.left_pane, weight=1)
            self.split.pane(self.right_pane, weight=2)
            self.split.sashpos(0, int(self.split.winfo_width() * .35))
        else:
            self.similar_preview.pack_forget()
            self.exact_preview.pack(fill='both', expand=True)
            self.split.pane(self.left_pane, weight=3)
            self.split.pane(self.right_pane, weight=2)
            self.split.sashpos(0, self.exact_sash or int(self.split.winfo_width() * .6))
        self.preview_mode = self.result_mode

    def schedule_preview_resize(self, event=None):
        if self.resize_job is not None:
            self.root.after_cancel(self.resize_job)
        self.resize_job = self.root.after(100, self.render_similar_preview)

    def render_similar_preview(self):
        if self.resize_job is not None:
            self.root.after_cancel(self.resize_job)
        self.resize_job = None
        if self.result_mode != 'similar':
            return
        self.gallery_photos = []
        for index, (canvas, source) in enumerate(zip(self.similar_canvases, self.preview_images)):
            canvas.delete('all')
            width, height = canvas.winfo_width(), canvas.winfo_height()
            if width <= 1 or height <= 1:
                width, height = 320, 320
            if source is None:
                canvas.create_text(width / 2, height / 2, text='此图片无法预览')
                continue
            im = source.copy()
            im.thumbnail((max(1, width - 12), max(1, height - 12)), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(im)
            self.gallery_photos.append(photo)
            if index == 0:
                self.photo = photo
            else:
                self.reference_photo = photo
            canvas.create_image(width / 2, height / 2, image=photo, anchor='center', tags=('preview_image',))

    def open_zoom(self, index):
        if self.result_mode != 'similar' or index >= len(self.preview_images):
            return
        source = self.preview_images[index]
        if source is None:
            return
        try:
            with Image.open(self.similar_paths[index].get()) as original:
                source = ImageOps.exif_transpose(original)
                source.thumbnail((2400, 2400))
                source = source.convert('RGB')
        except (OSError, ValueError, IndexError):
            pass
        self.close_zoom()
        self.zoom_source = source
        self.zoom_overlay = tk.Frame(self.root, background='#17202b')
        self.zoom_overlay.place(x=0, y=0, relwidth=1, relheight=1)
        self.zoom_overlay.lift()
        hint = tk.Label(self.zoom_overlay, text='右键点击恢复整组预览 · Esc 也可退出',
                        background='#17202b', foreground='white', pady=12)
        hint.pack(side='bottom', fill='x')
        hint.bind('<Button-3>', self.close_zoom)
        self.zoom_canvas = tk.Canvas(self.zoom_overlay, background='#17202b', highlightthickness=0, cursor='hand2')
        self.zoom_canvas.pack(fill='both', expand=True)
        self.zoom_canvas.bind('<Button-3>', self.close_zoom)
        self.zoom_canvas.bind('<Configure>', self.schedule_zoom_resize)
        self.zoom_canvas.focus_set()
        self.root.update_idletasks()
        self.render_zoom()

    def schedule_zoom_resize(self, event=None):
        if self.zoom_resize_job is not None:
            self.root.after_cancel(self.zoom_resize_job)
        self.zoom_resize_job = self.root.after(80, self.render_zoom)

    def render_zoom(self):
        if self.zoom_resize_job is not None:
            self.root.after_cancel(self.zoom_resize_job)
            self.zoom_resize_job = None
        if self.zoom_overlay is None or self.zoom_source is None:
            return
        width = max(1, self.zoom_canvas.winfo_width())
        height = max(1, self.zoom_canvas.winfo_height())
        source = self.zoom_source
        scale = min(max(1, width - 24) / source.width, max(1, height - 24) / source.height)
        image = source.resize((max(1, round(source.width * scale)), max(1, round(source.height * scale))), Image.Resampling.LANCZOS)
        self.zoom_photo = ImageTk.PhotoImage(image)
        self.zoom_canvas.delete('all')
        self.zoom_canvas.create_image(width / 2, height / 2, image=self.zoom_photo, anchor='center')

    def close_zoom(self, event=None):
        if self.zoom_resize_job is not None:
            self.root.after_cancel(self.zoom_resize_job)
            self.zoom_resize_job = None
        if self.zoom_overlay is not None:
            self.zoom_overlay.destroy()
            self.zoom_overlay = None
            self.tree.focus_set()
        self.zoom_source = None
        self.zoom_photo = None

    def move(self):
        chosen = [self.rows[r] for r in self.checked]
        if not chosen:
            messagebox.showinfo('未勾选文件', '请点击文件左侧的方框勾选要移走的副本。')
            return
        paths = {p for p, _, _ in chosen}
        for _, sha, _ in chosen:
            if not set(self.groups[sha]) - paths:
                messagebox.showwarning('需要保留一份', '每组重复文件至少要保留一份，请调整勾选。')
                return
        if self.result_mode == 'similar':
            for p, key, _ in chosen:
                if not any(distance(self.records[p]['phash'], self.records[q]['phash']) <= self.result_threshold
                           for q in self.groups[key] if q not in paths):
                    messagebox.showwarning('需要保留相似图片', f'{Path(p).name} 没有达到阈值的未勾选参考图。\n请多保留一张直接相似的图片。')
                    return
        if not messagebox.askyesno('确认移入回收站', f'将 {len(chosen)} 个文件移入软件回收站？\n原文件夹中的这些文件将被移走，可在回收站恢复。'):
            return
        def work():
            errors, moved = [], []
            for p, sha, _ in chosen:
                try:
                    peers = [q for q in self.groups[sha] if q not in paths]
                    if self.result_mode == 'similar':
                        self.trash.put_similar(p, self.records, peers, self.result_threshold)
                    else:
                        self.trash.put(p, sha, peers)
                    moved.append(p)
                except Exception as e:
                    errors.append(f'{p}: {e}')
            return moved, errors
        def done(result):
            moved, errors = result
            self.groups = {h: [p for p in ps if p not in moved] for h, ps in self.groups.items()}
            self.groups = {h: ps for h, ps in self.groups.items() if len(ps) > 1}
            self.populate()
            self.refresh_bin()
            self.status.set(f'已移入回收站 {len(moved)} 个文件 · 失败 {len(errors)} 个')
            if errors:
                messagebox.showwarning('部分文件移动失败', '\n'.join(errors))
        self.run(work, done)

    def select_all_bin(self):
        if not self.busy:
            self.bin_tree.selection_set(self.bin_tree.get_children())

    def refresh_bin(self):
        self.bin_tree.delete(*self.bin_tree.get_children())
        for key, original, stored, sha, date in self.trash.entries():
            self.bin_tree.insert('', 'end', iid=key, values=(Path(original).name, original, date.replace('T', ' ')))

    def bin_action(self, permanent):
        keys = self.bin_tree.selection()
        if not keys:
            messagebox.showinfo('未选择文件', '请先在回收站列表中选中文件，可按 Ctrl 或 Shift 多选。')
            return
        if permanent and not messagebox.askyesno('永久删除 — 无法恢复', f'永久删除选中的 {len(keys)} 个文件？\n此操作无法通过本软件撤销。', icon='warning', default='no'):
            return
        def work():
            errors = []
            for key in keys:
                try:
                    (self.trash.delete if permanent else self.trash.restore)(key)
                except Exception as e:
                    errors.append(str(e))
            return errors
        def done(errors):
            self.refresh_bin()
            self.status.set(f'{"永久删除" if permanent else "恢复"}完成 · 成功 {len(keys) - len(errors)} 个 · 失败 {len(errors)} 个。恢复后可重新扫描。')
            if errors:
                messagebox.showwarning('部分操作未完成', '\n'.join(errors))
        self.run(work, done)

    def close(self):
        if self.busy:
            messagebox.showinfo('正在处理', '请等待当前操作结束。扫描可点击“取消扫描”。')
            return
        self.remember_folder()
        self.root.destroy()


if __name__ == '__main__':
    import msvcrt
    lock = open(BASE / '.picdesame.lock', 'a+b')
    lock.seek(0)
    if not lock.read(1):
        lock.write(b'0')
        lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        messagebox.showinfo('PicDeSame', '软件已经在运行，请使用已打开的窗口。')
        raise SystemExit(0)
    root = tk.Tk()
    App(root)
    root.mainloop()
