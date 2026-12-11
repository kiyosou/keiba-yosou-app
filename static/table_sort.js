// 表の並べ替え(共通): <table class="js-sort"> の見出しに class="sort-th" と data-col(列の番号, 0から) を付けると、
// クリックで並べ替えできる。もう一度押すと逆順。data-first="desc" なら1回目は大きい順。
// 数字でない値("-" など)は、どちらの向きでも下に置く。data-col="orig" は元の並び(新しい順など)に戻す。
document.querySelectorAll("table.js-sort").forEach(table => {
    const head = table.rows[0];
    const body = head.parentNode;
    const rows = [...table.rows].slice(1);
    rows.forEach((tr, i) => { tr.dataset.orig = i; });
    let curCol = null, curDir = null;
    head.querySelectorAll(".sort-th").forEach(th => {
        if (!th.querySelector(".sort-ind")) th.insertAdjacentHTML("beforeend", '<span class="sort-ind"></span>');
        th.addEventListener("click", () => {
            const col = th.dataset.col;
            const dir = (curCol === col) ? (curDir === "asc" ? "desc" : "asc") : (th.dataset.first || "asc");
            curCol = col; curDir = dir;
            const val = tr => {
                if (col === "orig") return parseFloat(tr.dataset.orig);
                const v = parseFloat((tr.cells[col] ? tr.cells[col].textContent : "").replace(/,/g, ""));
                return isNaN(v) ? null : v;
            };
            const list = [...table.rows].slice(1).map(tr => ({ tr, v: val(tr), o: parseFloat(tr.dataset.orig) }));
            list.sort((a, b) => {
                if (a.v === null && b.v === null) return a.o - b.o;
                if (a.v === null) return 1;
                if (b.v === null) return -1;
                if (a.v !== b.v) return dir === "asc" ? a.v - b.v : b.v - a.v;
                return a.o - b.o;
            });
            list.forEach(x => body.appendChild(x.tr));
            head.querySelectorAll(".sort-th").forEach(h => {
                h.classList.toggle("sorted", h === th);
                h.querySelector(".sort-ind").textContent = (h === th) ? (dir === "asc" ? " ▲" : " ▼") : "";
            });
        });
    });
});
