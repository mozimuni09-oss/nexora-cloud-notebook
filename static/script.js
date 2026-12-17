
const cellsContainer = document.getElementById("cells");
const globalStatus = document.getElementById("globalStatus");

let cells = [];
let nextCellId = 1;

function setStatus(message) {
    globalStatus.textContent = message;
}

function createCell(code = "") {
    const cell = {
        id: nextCellId++,
        code,
        output: "",
        status: "idle"
    };

    cells.push(cell);
    renderCells();

    return cell;
}

function renderCells() {
    cellsContainer.replaceChildren();

    cells.forEach((cell, index) => {
        const wrapper = document.createElement("section");
        wrapper.className = "cell";

        const header = document.createElement("div");
        header.className = "cell-header";

        const label = document.createElement("span");
        label.textContent = `In [${index + 1}]`;

        const actions = document.createElement("div");
        actions.className = "cell-actions";

        const runButton = document.createElement("button");
        runButton.className = "run-cell";
        runButton.textContent = "▶ Run";
        runButton.onclick = () => runCell(cell.id);

        const deleteButton = document.createElement("button");
        deleteButton.textContent = "Delete";
        deleteButton.onclick = () => deleteCell(cell.id);

        actions.append(runButton, deleteButton);
        header.append(label, actions);

        const editor = document.createElement("textarea");
        editor.className = "code-editor";
        editor.value = cell.code;
        editor.placeholder = "# Write your Python code here...";
        editor.spellcheck = false;

        editor.addEventListener("input", () => {
            cell.code = editor.value;
        });

        editor.addEventListener("keydown", event => {
            if (event.key === "Tab") {
                event.preventDefault();

                const start = editor.selectionStart;
                const end = editor.selectionEnd;

                editor.setRangeText("    ", start, end, "end");

                cell.code = editor.value;
            }

            if (
                event.key === "Enter" &&
                (event.ctrlKey || event.metaKey)
            ) {
                event.preventDefault();
                runCell(cell.id);
            }
        });

        const output = document.createElement("div");
        output.className = "output";

        if (cell.output) {
            output.style.display = "block";
            output.textContent = cell.output;
        }

        wrapper.append(header, editor, output);
        cellsContainer.appendChild(wrapper);
    });
}

function deleteCell(id) {
    cells = cells.filter(cell => cell.id !== id);

    if (cells.length === 0) {
        createCell();
        return;
    }

    renderCells();
    setStatus("Cell deleted.");
}

function addCell() {
    createCell();
    setStatus("New Python cell added.");
}

async function runCell(id) {
    const cell = cells.find(item => item.id === id);

    if (!cell) return;

    if (!cell.code.trim()) {
        cell.output = "Write some Python code first.";
        renderCells();
        return;
    }

    cell.status = "running";
    cell.output = "Submitting execution request...";
    renderCells();

    setStatus("Sending code to the execution service...");

    try {
        const response = await fetch("/api/run", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                code: cell.code
            })
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(data.detail || "Execution request failed.");
        }

        cell.output = data.output ||
            data.message ||
            "No output returned.";

        cell.status = data.success ? "completed" : "pending";

        setStatus(
            data.success
                ? "Cell execution completed."
                : "Execution service is not configured yet."
        );

    } catch (error) {
        cell.output = "Error: " + error.message;
        cell.status = "error";
        setStatus("Execution request failed.");
    }

    renderCells();
}

async function runAll() {
    if (cells.length === 0) {
        setStatus("Add a code cell first.");
        return;
    }

    for (const cell of [...cells]) {
        await runCell(cell.id);
    }

    setStatus("Finished processing all notebook cells.");
}

function clearOutputs() {
    cells.forEach(cell => {
        cell.output = "";
        cell.status = "idle";
    });

    renderCells();
    setStatus("All outputs cleared.");
}

function saveNotebook() {
    const notebook = {
        title: document.getElementById("notebookTitle").value,
        cells: cells,
        savedAt: new Date().toISOString()
    };

    try {
        localStorage.setItem(
            "nexora_notebook",
            JSON.stringify(notebook)
        );

        setStatus("Notebook saved in this browser.");
    } catch (error) {
        setStatus("Could not save notebook: " + error.message);
    }
}

function loadNotebook() {
    try {
        const saved = localStorage.getItem("nexora_notebook");

        if (!saved) {
            createCell(
                'print("Welcome to NEXORA Cloud Notebook!")\nprint("Ready to code.")'
            );
            return;
        }

        const notebook = JSON.parse(saved);

        document.getElementById("notebookTitle").value =
            notebook.title || "Untitled Notebook";

        cells = Array.isArray(notebook.cells)
            ? notebook.cells
            : [];

        nextCellId = Math.max(
            0,
            ...cells.map(cell => Number(cell.id) || 0)
        ) + 1;

        if (cells.length === 0) {
            createCell();
        } else {
            renderCells();
        }

        setStatus("Saved notebook restored.");

    } catch (error) {
        createCell();
        setStatus("Could not restore notebook.");
    }
}

document.getElementById("addCell").addEventListener(
    "click",
    addCell
);

document.getElementById("addCellBottom").addEventListener(
    "click",
    addCell
);

document.getElementById("runAll").addEventListener(
    "click",
    runAll
);

document.getElementById("clearAll").addEventListener(
    "click",
    clearOutputs
);

document.getElementById("saveNotebook").addEventListener(
    "click",
    saveNotebook
);

loadNotebook();
