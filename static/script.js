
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
        input: "",
        inputVisible: false,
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
        runButton.textContent =
            cell.status === "running" ? "Running..." : "▶ Run";
        runButton.disabled = cell.status === "running";
        runButton.onclick = () => runCell(cell.id);

        const inputButton = document.createElement("button");
        inputButton.textContent = "Input";
        inputButton.className = "input-toggle";
        inputButton.setAttribute(
            "aria-expanded",
            String(cell.inputVisible)
        );
        inputButton.onclick = () => {
            cell.inputVisible = !cell.inputVisible;
            renderCells();
        };

        const deleteButton = document.createElement("button");
        deleteButton.textContent = "Delete";
        deleteButton.onclick = () => deleteCell(cell.id);

        actions.append(runButton, inputButton, deleteButton);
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

        wrapper.append(header, editor);

        // Only display the input panel when requested.
        if (cell.inputVisible) {
            const inputPanel = document.createElement("div");
            inputPanel.className = "input-panel";

            const inputLabel = document.createElement("label");
            inputLabel.textContent = "Python Input (stdin)";
            inputLabel.style.display = "block";
            inputLabel.style.marginBottom = "8px";

            const inputArea = document.createElement("textarea");
            inputArea.className = "code-editor";
            inputArea.value = cell.input;
            inputArea.placeholder =
                "Enter answers here, one per line...";
            inputArea.style.minHeight = "75px";
            inputArea.spellcheck = false;

            inputArea.addEventListener("input", () => {
                cell.input = inputArea.value;
            });

            const closeButton = document.createElement("button");
            closeButton.textContent = "Close Input";
            closeButton.onclick = () => {
                cell.inputVisible = false;
                renderCells();
            };

            inputPanel.append(
                inputLabel,
                inputArea,
                closeButton
            );

            wrapper.appendChild(inputPanel);
        }

        const output = document.createElement("div");
        output.className = "output";

        if (cell.output) {
            output.style.display = "block";
            output.textContent = cell.output;
        }

        wrapper.appendChild(output);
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
    cell.output = "Executing Python code...";
    renderCells();

    setStatus("Sending code to OnlineCompiler...");

    try {
        const response = await fetch("/api/run", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                code: cell.code,
                input: cell.input || ""
            })
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(
                data.detail || "Execution request failed."
            );
        }

        let result = data.output || "";

        if (data.error) {
            result += (result ? "\n" : "") + data.error;
        }

        cell.output = result ||
            data.message ||
            "Execution completed with no output.";

        cell.status = data.success ? "completed" : "error";

        setStatus(
            data.success
                ? "Python execution completed."
                : "Python execution finished with an error."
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
        cells,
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
                'print("Welcome to NEXORA Cloud Notebook!")'
            );
            return;
        }

        const notebook = JSON.parse(saved);

        document.getElementById("notebookTitle").value =
            notebook.title || "Untitled Notebook";

        cells = Array.isArray(notebook.cells)
            ? notebook.cells.map(cell => ({
                ...cell,
                input: cell.input || "",
                inputVisible: false,
                status: "idle"
            }))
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
    "click", addCell
);

document.getElementById("addCellBottom").addEventListener(
    "click", addCell
);

document.getElementById("runAll").addEventListener(
    "click", runAll
);

document.getElementById("clearAll").addEventListener(
    "click", clearOutputs
);

document.getElementById("saveNotebook").addEventListener(
    "click", saveNotebook
);

loadNotebook();
