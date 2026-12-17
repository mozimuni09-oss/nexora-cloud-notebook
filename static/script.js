
"use strict";

/* =====================================
   NEXORA CLOUD NOTEBOOK
   Fresh notebook interface controller
===================================== */

const cellsContainer = document.getElementById("cells");
const globalStatus = document.getElementById("globalStatus");
const notebookTitle = document.getElementById("notebookTitle");

let cells = [];
let nextCellId = 1;

function setStatus(message) {
    if (globalStatus) {
        globalStatus.textContent = message;
    }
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

function createButton(text, className, callback) {
    const button = document.createElement("button");

    button.type = "button";
    button.textContent = text;
    button.className = className;
    button.addEventListener("click", callback);

    return button;
}

function renderCells() {
    if (!cellsContainer) return;

    cellsContainer.replaceChildren();

    cells.forEach((cell, index) => {
        const wrapper = document.createElement("section");
        wrapper.className = "cell";

        // Cell header
        const header = document.createElement("div");
        header.className = "cell-header";

        const label = document.createElement("span");
        label.textContent = `In [${index + 1}]`;

        const actions = document.createElement("div");
        actions.className = "cell-actions";

        const runButton = createButton(
            cell.status === "running" ? "Running..." : "▶ Run",
            "run-cell",
            () => runCell(cell.id)
        );

        runButton.disabled = cell.status === "running";

        const inputButton = createButton(
            cell.inputVisible ? "Hide Input" : "Input",
            "input-toggle",
            () => {
                cell.inputVisible = !cell.inputVisible;
                renderCells();
            }
        );

        inputButton.setAttribute(
            "aria-expanded",
            String(cell.inputVisible)
        );

        const deleteButton = createButton(
            "Delete",
            "delete-cell",
            () => deleteCell(cell.id)
        );

        actions.append(runButton, inputButton, deleteButton);
        header.append(label, actions);

        // Python code editor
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

        // Hidden input panel
        if (cell.inputVisible) {
            const panel = document.createElement("div");
            panel.className = "input-panel";

            const heading = document.createElement("div");
            heading.textContent = "Python Input (stdin)";
            heading.className = "input-heading";

            const description = document.createElement("p");
            description.textContent =
                "Enter answers in order, one per line.";
            description.className = "input-description";

            const inputArea = document.createElement("textarea");
            inputArea.className = "input-editor";
            inputArea.value = cell.input;
            inputArea.placeholder =
                "Example:\nMustapha\n18";
            inputArea.spellcheck = false;

            inputArea.addEventListener("input", () => {
                cell.input = inputArea.value;
            });

            const closeButton = createButton(
                "Close Input",
                "close-input",
                () => {
                    cell.inputVisible = false;
                    renderCells();
                }
            );

            panel.append(
                heading,
                description,
                inputArea,
                closeButton
            );

            wrapper.appendChild(panel);
        }

        // Output area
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

    if (!cell || cell.status === "running") return;

    if (!cell.code.trim()) {
        cell.output = "Write some Python code first.";
        renderCells();
        return;
    }

    cell.status = "running";
    cell.output = "Executing Python code...";
    renderCells();

    setStatus("Connecting to Python execution service...");

    try {
        const response = await fetch("/api/run", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                code: cell.code,
                input: cell.input
            })
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(
                data.detail || "Python execution failed."
            );
        }

        const output = data.output || "";
        const error = data.error || "";

        cell.output = [output, error]
            .filter(Boolean)
            .join("\n") ||
            data.message ||
            "Execution completed with no output.";

        cell.status = data.success ? "completed" : "error";

        setStatus(
            data.success
                ? "Python execution completed."
                : "Python execution returned an error."
        );

    } catch (error) {
        cell.output = "Error: " + error.message;
        cell.status = "error";
        setStatus("Execution request failed.");
    }

    renderCells();
}

async function runAll() {
    if (!cells.length) {
        setStatus("Add a code cell first.");
        return;
    }

    for (const cell of [...cells]) {
        await runCell(cell.id);
    }

    setStatus("All cells processed.");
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
        title: notebookTitle ? notebookTitle.value : "Untitled Notebook",
        cells,
        savedAt: new Date().toISOString()
    };

    try {
        localStorage.setItem(
            "nexora_notebook",
            JSON.stringify(notebook)
        );

        setStatus("Notebook saved successfully.");
    } catch (error) {
        setStatus("Could not save notebook: " + error.message);
    }
}

function loadNotebook() {
    try {
        const saved = localStorage.getItem("nexora_notebook");

        if (!saved) {
            createCell(
                'name = input("What is your name? ")\\nprint("Welcome", name)'
            );
            return;
        }

        const notebook = JSON.parse(saved);

        if (notebookTitle) {
            notebookTitle.value =
                notebook.title || "Untitled Notebook";
        }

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

        setStatus("Notebook restored.");

    } catch (error) {
        cells = [];
        createCell();
        setStatus("A new notebook was created.");
    }
}

// Connect toolbar buttons
function connectButton(id, callback) {
    const element = document.getElementById(id);

    if (element) {
        element.addEventListener("click", callback);
    }
}

connectButton("addCell", addCell);
connectButton("addCellBottom", addCell);
connectButton("runAll", runAll);
connectButton("clearAll", clearOutputs);
connectButton("saveNotebook", saveNotebook);

// Start notebook
loadNotebook();
