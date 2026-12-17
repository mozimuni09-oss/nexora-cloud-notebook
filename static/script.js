
/* =========================================
   NEXORA AI BUILDER
   Main workspace controller
========================================= */

const API = {
    generate: "/api/ai/generate",
    edit: "/api/ai/edit",
    publish: "/api/publish",
    health: "/api/health"
};

const STORAGE_KEY = "nexora_ai_projects_v1";

let project = {
    id: null,
    name: "Untitled Project",
    description: "",
    files: {}
};

let activeFile = null;
let isGenerating = false;
let isPublishing = false;

/* =========================================
   ELEMENTS
========================================= */

const $ = id => document.getElementById(id);

const promptInput = $("aiPrompt");
const generateButton = $("generateButton");
const chatMessages = $("chatMessages");
const fileTree = $("fileTree");
const codeEditor = $("codeEditor");
const previewView = $("previewView");
const codeView = $("codeView");
const globalStatus = $("globalStatus");

/* =========================================
   UTILITIES
========================================= */

function showToast(message, type = "success") {
    const container = $("toastContainer");
    if (!container) return;

    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.textContent = message;

    container.appendChild(toast);
    setTimeout(() => toast.remove(), 3500);
}

function setStatus(message) {
    if (globalStatus) {
        globalStatus.textContent = message;
    }
}

function escapeHTML(value) {
    return String(value).replace(/[&<>"']/g, char => ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#039;"
    })[char]);
}

function setAgentStatus(message) {
    const element = $("agentStatus");

    if (element) {
        element.innerHTML = `
            <span class="status-dot"></span>
            ${escapeHTML(message)}
        `;
    }
}

function getStorage() {
    try {
        return JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
    } catch {
        return {};
    }
}

function saveStorage() {
    try {
        const projects = getStorage();

        if (!project.id) {
            project.id = "project_" + Date.now();
        }

        projects[project.id] = {
            ...project,
            updatedAt: new Date().toISOString()
        };

        localStorage.setItem(
            STORAGE_KEY,
            JSON.stringify(projects)
        );

        return true;
    } catch (error) {
        console.error(error);

        showToast(
            "Could not save project. Browser storage may be full.",
            "error"
        );

        return false;
    }
}

function updateProjectName() {
    const element = $("projectName");
    if (element) element.textContent = project.name;
}

/* =========================================
   AUTOMATIC BUILD / EDIT MODE
========================================= */

function hasApplication() {
    return Object.values(project.files).some(
        content =>
            typeof content === "string" &&
            content.trim().length > 0
    );
}

function updateBuildButton() {
    if (!generateButton) return;
    if (isGenerating) return;

    if (hasApplication()) {
        generateButton.innerHTML =
            "<span>✦</span> Edit application <span>→</span>";
    } else {
        generateButton.innerHTML =
            "<span>✦</span> Build application <span>→</span>";
    }
}

async function submitPrompt() {
    if (isGenerating) return;

    if (hasApplication()) {
        await editProject();
    } else {
        await generateProject();
    }
}

/* =========================================
   CHAT
========================================= */

function addChatMessage(message, role = "assistant") {
    if (!chatMessages) return null;

    const element = document.createElement("div");

    element.className = `chat-message ${role}`;
    element.textContent = message;

    chatMessages.appendChild(element);
    chatMessages.scrollTop = chatMessages.scrollHeight;

    return element;
}

function removeWelcomeScreen() {
    const welcome = document.querySelector(".welcome-message");

    if (welcome) {
        welcome.remove();
    }
}

/* =========================================
   AI GENERATION
========================================= */

async function generateProject() {
    const prompt = promptInput.value.trim();

    if (prompt.length < 5) {
        showToast("Please describe your application first.", "error");
        promptInput.focus();
        return;
    }

    if (isGenerating) return;

    isGenerating = true;

    generateButton.disabled = true;
    generateButton.textContent = "Generating...";

    setAgentStatus("Building application");
    setStatus("NEXORA is generating your application...");

    removeWelcomeScreen();
    addChatMessage(prompt, "user");

    const typing = addChatMessage(
        "NEXORA is designing your application and generating its files. This may take a little while...",
        "assistant"
    );

    try {
        const requestBody = { prompt };

        // Include the selected screenshot when available.
        if (referenceImageFile) {
            const imageBase64 = await fileToBase64(referenceImageFile);

            requestBody.image_base64 = imageBase64;
            requestBody.image_mime_type = referenceImageFile.type;
        }

        const response = await fetch(API.generate, {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify(requestBody)
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(
                data.detail || "Application generation failed."
            );
        }

        if (!data.success || !data.project || !data.project.files) {
            throw new Error("NEXORA returned an invalid project.");
        }

        const newFiles = {};

        data.project.files.forEach(file => {
            if (
                file &&
                typeof file.path === "string" &&
                typeof file.content === "string"
            ) {
                newFiles[file.path] = file.content;
            }
        });

        if (!Object.keys(newFiles).length) {
            throw new Error("The AI did not return usable files.");
        }

        project = {
            id: project.id || "project_" + Date.now(),
            name: data.project.name || "Untitled Project",
            description: data.project.description || "",
            files: newFiles
        };

        typing.remove();

        updateProjectName();
        renderFileTree();

        const fileCount = Object.keys(project.files).length;

        addChatMessage(
            `Your application "${project.name}" has been generated successfully. I created ${fileCount} files. You can inspect and edit them in the file explorer.`,
            "assistant"
        );

        const firstHTML = Object.keys(project.files).find(
            path => path.split("/").pop().toLowerCase() === "index.html"
        );

        const firstFile = firstHTML || Object.keys(project.files)[0];

        openFile(firstFile);
        renderPreview();

        saveStorage();

        showToast("Your application has been generated!");

        setStatus(`Generation complete · ${fileCount} files created`);
        setAgentStatus("AI ready");

        promptInput.value = "";

        referenceImageFile = null;

        if (imageInput) imageInput.value = "";
        if (selectedImage) selectedImage.classList.add("hidden");
        if (selectedImageName) selectedImageName.textContent = "";

    } catch (error) {
        console.error("NEXORA generation error:", error);

        if (typing) typing.remove();

        addChatMessage(
            "I couldn't complete the build: " + error.message,
            "error"
        );

        showToast(error.message, "error");

        setStatus("Generation failed");
        setAgentStatus("Build failed");

    } finally {
        isGenerating = false;
        generateButton.disabled = false;
        updateBuildButton();
    }
}

/* =========================================
   SCREENSHOT CONVERSION
========================================= */

function fileToBase64(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();

        reader.onload = () => {
            const result = String(reader.result || "");
            const commaIndex = result.indexOf(",");

            if (commaIndex === -1) {
                reject(new Error("Could not read screenshot."));
                return;
            }

            resolve(result.substring(commaIndex + 1));
        };

        reader.onerror = () => {
            reject(new Error("Could not read screenshot."));
        };

        reader.readAsDataURL(file);
    });
}

/* =========================================
   AI PROJECT EDITING
========================================= */

async function editProject() {
    const prompt = promptInput.value.trim();

    if (prompt.length < 3) {
        showToast("Describe what you want to change.", "error");
        promptInput.focus();
        return;
    }

    if (!hasApplication()) {
        showToast("Create or open a project before editing.", "error");
        return;
    }

    if (isGenerating) return;

    if (activeFile && codeEditor) {
        project.files[activeFile] = codeEditor.value;
    }

    isGenerating = true;

    generateButton.disabled = true;
    generateButton.textContent = "Editing...";

    setAgentStatus("Editing application");
    setStatus("NEXORA is updating your project...");

    removeWelcomeScreen();
    addChatMessage(prompt, "user");

    const typing = addChatMessage(
        "NEXORA is reviewing your existing files and making the requested changes...",
        "assistant"
    );

    try {
        const files = Object.entries(project.files).map(
            ([path, content]) => ({ path, content })
        );

        const response = await fetch(API.edit, {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                prompt,
                files
            })
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(data.detail || "AI editing failed.");
        }

        if (
            !data.success ||
            !Array.isArray(data.updated_files) ||
            !data.updated_files.length
        ) {
            throw new Error("NEXORA returned no updated files.");
        }

        let updatedCount = 0;

        data.updated_files.forEach(file => {
            if (
                file &&
                typeof file.path === "string" &&
                typeof file.content === "string"
            ) {
                project.files[file.path] = file.content;
                updatedCount++;
            }
        });

        if (!updatedCount) {
            throw new Error("No valid updated files were returned.");
        }

        typing.remove();

        renderFileTree();

        if (activeFile && project.files[activeFile] !== undefined) {
            codeEditor.value = project.files[activeFile];
        }

        renderPreview();
        saveStorage();

        addChatMessage(
            (data.summary || "Your application has been updated.") +
            "\n\nUpdated " + updatedCount + " file(s).",
            "assistant"
        );

        showToast("Application updated successfully!");

        setStatus("Editing complete · " + updatedCount + " files updated");
        setAgentStatus("AI ready");

        promptInput.value = "";

    } catch (error) {
        console.error("NEXORA editing error:", error);

        typing.remove();

        addChatMessage(
            "I couldn't edit your application: " + error.message,
            "error"
        );

        showToast(error.message, "error");

        setStatus("Editing failed");
        setAgentStatus("Edit failed");

    } finally {
        isGenerating = false;
        generateButton.disabled = false;
        updateBuildButton();
    }
}

/* =========================================
   FILE EXPLORER
========================================= */

function renderFileTree() {
    fileTree.replaceChildren();

    const paths = Object.keys(project.files).sort();

    if (!paths.length) {
        const empty = document.createElement("div");

        empty.className = "empty-files";
        empty.textContent = "Your project files will appear here.";

        fileTree.appendChild(empty);
        return;
    }

    paths.forEach(path => {
        const button = document.createElement("button");

        button.className = "file-item";

        if (path === activeFile) {
            button.classList.add("active");
        }

        const icon = document.createElement("span");
        icon.className = "file-icon";
        icon.textContent = "◇";

        const name = document.createElement("span");
        name.textContent = path;

        name.style.overflow = "hidden";
        name.style.textOverflow = "ellipsis";
        name.style.whiteSpace = "nowrap";

        button.append(icon, name);
        button.title = path;

        button.addEventListener("click", () => {
            openFile(path);
        });

        fileTree.appendChild(button);
    });
}

function openFile(path) {
    if (!(path in project.files)) return;

    activeFile = path;

    $("activeFileName").textContent = path;
    codeEditor.value = project.files[path];

    renderFileTree();
    switchToCodeView();

    setStatus("Editing " + path);
}

function saveActiveFile() {
    if (!activeFile) {
        showToast("Select a file first.", "error");
        return;
    }

    project.files[activeFile] = codeEditor.value;

    renderFileTree();
    renderPreview();
    saveStorage();
    updateBuildButton();

    showToast("File saved successfully.");
    setStatus("Saved " + activeFile);
}

/* =========================================
   WEB APPLICATION PREVIEW
========================================= */

function findProjectFile(reference) {
    const clean = reference
        .split("?")[0]
        .split("#")[0]
        .replace(/^\.\//, "")
        .replace(/^\/+/, "");

    if (project.files[clean] !== undefined) {
        return project.files[clean];
    }

    const match = Object.keys(project.files).find(
        path =>
            path.endsWith("/" + clean) ||
            path.split("/").pop() === clean
    );

    return match ? project.files[match] : null;
}

function buildPreviewHTML() {
    const htmlPath = Object.keys(project.files).find(
        path => path.split("/").pop().toLowerCase() === "index.html"
    );

    if (!htmlPath) return null;

    let html = project.files[htmlPath];

    const basePath = htmlPath.includes("/")
        ? htmlPath.substring(0, htmlPath.lastIndexOf("/") + 1)
        : "";

    html = html.replace(
        /<link\b([^>]*?)href=["']([^"']+\.css(?:\?[^"']*)?)["']([^>]*)>/gi,
        (original, before, reference, after) => {
            if (/^(https?:|\/\/|data:)/i.test(reference)) {
                return original;
            }

            const cssPath = basePath + reference.replace(/^\.\//, "");
            const css = findProjectFile(cssPath);

            if (css === null) return original;

            return `<style>${css.replace(/<\/style/gi, "<\\/style")}</style>`;
        }
    );

    html = html.replace(
        /<script\b([^>]*?)src=["']([^"']+\.js(?:\?[^"']*)?)["']([^>]*)>\s*<\/script>/gi,
        (original, before, reference, after) => {
            if (/^(https?:|\/\/|data:)/i.test(reference)) {
                return original;
            }

            const jsPath = basePath + reference.replace(/^\.\//, "");
            const js = findProjectFile(jsPath);

            if (js === null) return original;

            return `<script>${js.replace(/<\/script/gi, "<\\/script")}<\/script>`;
        }
    );

    return html;
}

function renderPreview() {
    const html = buildPreviewHTML();

    if (!html) {
        previewView.replaceChildren();

        const empty = document.createElement("div");
        empty.className = "preview-empty";

        const heading = document.createElement("h3");
        heading.textContent = "No web preview available";

        const message = document.createElement("p");
        message.textContent =
            "This project does not contain an index.html file. You can still inspect its files in the code editor.";

        empty.append(heading, message);
        previewView.appendChild(empty);

        return;
    }

    const frame = document.createElement("iframe");

    frame.className = "preview-frame";
    frame.title = "NEXORA application preview";
    frame.setAttribute("sandbox", "allow-scripts allow-forms");
    frame.srcdoc = html;

    previewView.replaceChildren(frame);

    setStatus("Application preview updated");
}

function openPreviewInNewTab() {
    const html = buildPreviewHTML();

    if (!html) {
        showToast("No HTML preview is available.", "error");
        return;
    }

    const url = URL.createObjectURL(
        new Blob([html], { type: "text/html" })
    );

    const tab = window.open(url, "_blank");

    if (!tab) {
        URL.revokeObjectURL(url);
        showToast("Allow pop-ups to open the preview.", "error");
        return;
    }

    setTimeout(() => URL.revokeObjectURL(url), 60000);
}

/* =========================================
   VIEW SWITCHING
========================================= */

function switchToPreviewView() {
    previewView.classList.remove("hidden");
    codeView.classList.add("hidden");

    $("previewTab").classList.add("active");
    $("codeTab").classList.remove("active");
}

function switchToCodeView() {
    previewView.classList.add("hidden");
    codeView.classList.remove("hidden");

    $("codeTab").classList.add("active");
    $("previewTab").classList.remove("active");
}

/* =========================================
   PROJECT MANAGEMENT
========================================= */

function saveProject() {
    if (!hasApplication()) {
        showToast("Generate an application before saving.", "error");
        return;
    }

    if (activeFile && codeEditor) {
        project.files[activeFile] = codeEditor.value;
    }

    if (saveStorage()) {
        showToast("Project saved in this browser.");
    }
}

function newProject() {
    if (
        hasApplication() &&
        !confirm("Start a new project? Save your current project first.")
    ) {
        return;
    }

    project = {
        id: null,
        name: "Untitled Project",
        description: "",
        files: {}
    };

    activeFile = null;

    updateProjectName();
    renderFileTree();

    chatMessages.replaceChildren();

    const welcome = document.createElement("div");
    welcome.className = "welcome-message";

    const title = document.createElement("h2");
    title.textContent = "Ready for your next idea?";

    const message = document.createElement("p");
    message.textContent =
        "Describe your application and NEXORA will start building.";

    welcome.append(title, message);
    chatMessages.appendChild(welcome);

    codeEditor.value = "";
    $("activeFileName").textContent = "No file selected";

    previewView.innerHTML = `
        <div class="preview-empty">
            <div class="preview-empty-icon">◫</div>
            <h3>Your application preview</h3>
            <p>Your next application will appear here.</p>
        </div>
    `;

    switchToPreviewView();

    updateBuildButton();
    setStatus("Ready for a new project");
}

function openSavedProjects() {
    const projects = getStorage();
    const entries = Object.entries(projects);

    if (!entries.length) {
        showToast("No saved projects found.", "error");
        return;
    }

    const names = entries.map(
        ([id, item], index) => `${index + 1}. ${item.name}`
    ).join("\n");

    const choice = prompt(
        "Enter the project number to open:\n\n" + names
    );

    if (choice === null) return;

    const index = Number(choice) - 1;

    if (
        !Number.isInteger(index) ||
        index < 0 ||
        index >= entries.length
    ) {
        showToast("Invalid project selection.", "error");
        return;
    }

    const [id, saved] = entries[index];

    project = {
        id,
        name: saved.name || "Untitled Project",
        description: saved.description || "",
        files: saved.files || {}
    };

    activeFile = null;

    updateProjectName();
    renderFileTree();

    chatMessages.replaceChildren();

    addChatMessage(
        `Project "${project.name}" loaded successfully.`,
        "assistant"
    );

    const firstHTML = Object.keys(project.files).find(
        path => path.split("/").pop().toLowerCase() === "index.html"
    );

    const firstFile = firstHTML || Object.keys(project.files)[0];

    if (firstFile) {
        openFile(firstFile);
    }

    renderPreview();

    updateBuildButton();
    showToast("Project loaded.");
}

/* =========================================
   ADD FILE
========================================= */

function addNewFile() {
    const path = prompt(
        "Enter the new file path (example: index.html or src/app.js):"
    );

    if (!path) return;

    const clean = path.trim();

    if (
        clean.includes("..") ||
        clean.startsWith("/") ||
        clean.includes("\\") ||
        clean.includes(":")
    ) {
        showToast("Invalid file path.", "error");
        return;
    }

    if (project.files[clean] !== undefined) {
        showToast("That file already exists.", "error");
        return;
    }

    project.files[clean] = "";

    renderFileTree();
    openFile(clean);
    saveStorage();

    updateBuildButton();

    showToast("New file created.");
}

/* =========================================
   CLOUDFLARE PUBLISHING
========================================= */

async function publishProject() {
    if (isPublishing) return;

    if (!hasApplication()) {
        showToast("Build an application before publishing.", "error");
        return;
    }

    // Preserve unsaved editor changes.
    if (activeFile && codeEditor) {
        project.files[activeFile] = codeEditor.value;
    }

    // Cloudflare Pages requires a root index.html.
    if (typeof project.files["index.html"] !== "string") {
        showToast(
            "Your application needs a root index.html file before publishing.",
            "error"
        );
        return;
    }

    isPublishing = true;

    const publishButton = $("publishProject");

    if (publishButton) {
        publishButton.disabled = true;
        publishButton.textContent = "Publishing...";
    }

    setAgentStatus("Publishing application");
    setStatus("Uploading your application to Cloudflare Pages...");

    const message = addChatMessage(
        "NEXORA is preparing your application for public deployment...",
        "assistant"
    );

    try {
        saveStorage();

        const files = Object.entries(project.files).map(
            ([path, content]) => ({
                path,
                content
            })
        );

        const response = await fetch(API.publish, {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                name: project.name,
                project_id: project.id,
                files
            })
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(
                data.detail || "Cloudflare publishing failed."
            );
        }

        if (!data.success || !data.url) {
            throw new Error(
                "Cloudflare did not return a public application URL."
            );
        }

        if (message) message.remove();

        const resultMessage = addChatMessage(
            `Your application "${project.name}" has been submitted to Cloudflare Pages.\n\nPublic URL: ${data.url}\n\nDeployment status: ${data.deployment_status || "Submitted"}\n\nYou can open your published application using the link below.`,
            "assistant"
        );

        if (resultMessage) {
            const link = document.createElement("a");

            link.href = data.url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            link.textContent = "Open published application";

            link.style.display = "inline-block";
            link.style.marginTop = "10px";
            link.style.color = "#7587ff";
            link.style.fontWeight = "600";

            resultMessage.appendChild(document.createElement("br"));
            resultMessage.appendChild(link);
        }

        showToast("Deployment submitted successfully!");

        setStatus("Publishing submitted · " + data.url);
        setAgentStatus("Deployment submitted");

        // Keep the returned URL available on the project.
        project.publishedUrl = data.url;
        project.deploymentId = data.deployment_id || null;

        saveStorage();

    } catch (error) {
        console.error("NEXORA publishing error:", error);

        if (message) message.remove();

        addChatMessage(
            "I couldn't publish your application: " + error.message,
            "error"
        );

        showToast(error.message, "error");

        setStatus("Publishing failed");
        setAgentStatus("Publishing failed");

    } finally {
        isPublishing = false;

        if (publishButton) {
            publishButton.disabled = false;
            publishButton.textContent = "Publish";
        }
    }
}

/* =========================================
   BACKEND HEALTH CHECK
========================================= */

async function checkConnection() {
    try {
        const response = await fetch(API.health);
        const data = await response.json();

        if (!response.ok) {
            throw new Error("Health check failed");
        }

        if ($("runtimeStatus")) {
            if (data.ai_configured) {
                $("runtimeStatus").textContent = "Gemini connected";
                setAgentStatus("AI ready");
            } else {
                $("runtimeStatus").textContent = "AI not configured";
                setAgentStatus("AI unavailable");
            }
        }

        if (!data.publishing_configured) {
            console.warn("Cloudflare publishing is not configured.");
        }

    } catch (error) {
        console.error(error);

        if ($("runtimeStatus")) {
            $("runtimeStatus").textContent = "Connection unavailable";
        }

        setAgentStatus("Connection error");
    }
}

/* =========================================
   SCREENSHOT UPLOAD
========================================= */

const uploadButton = $("uploadImage");
const imageInput = $("referenceImage");
const selectedImage = $("selectedImage");
const selectedImageName = $("selectedImageName");
const removeImageButton = $("removeImage");

let referenceImageFile = null;

if (uploadButton && imageInput) {
    uploadButton.addEventListener("click", () => {
        imageInput.click();
    });

    imageInput.addEventListener("change", () => {
        const file = imageInput.files[0];

        if (!file) return;

        const allowedTypes = [
            "image/png",
            "image/jpeg",
            "image/webp"
        ];

        if (!allowedTypes.includes(file.type)) {
            showToast(
                "Please select a PNG, JPG or WebP image.",
                "error"
            );

            imageInput.value = "";
            return;
        }

        if (file.size > 5 * 1024 * 1024) {
            showToast("Image must be smaller than 5 MB.", "error");
            imageInput.value = "";
            return;
        }

        referenceImageFile = file;

        if (selectedImageName) {
            selectedImageName.textContent = file.name;
        }

        if (selectedImage) {
            selectedImage.classList.remove("hidden");
        }

        showToast("Screenshot selected successfully.");
    });
}

if (removeImageButton && imageInput) {
    removeImageButton.addEventListener("click", () => {
        referenceImageFile = null;
        imageInput.value = "";

        if (selectedImage) {
            selectedImage.classList.add("hidden");
        }

        if (selectedImageName) {
            selectedImageName.textContent = "";
        }

        showToast("Screenshot removed.");
    });
}

/* =========================================
   MAIN BUILD / EDIT BUTTON
========================================= */

if (generateButton) {
    generateButton.addEventListener("click", submitPrompt);
}

/* =========================================
   PROMPT KEYBOARD SHORTCUT
========================================= */

if (promptInput) {
    promptInput.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            submitPrompt();
        }
    });
}

/* =========================================
   SUGGESTION CARDS
========================================= */

document.querySelectorAll(".suggestion-card").forEach(button => {
    button.addEventListener("click", () => {
        promptInput.value = button.dataset.prompt || "";
        promptInput.focus();
    });
});

/* =========================================
   WORKSPACE EVENT LISTENERS
========================================= */

if ($("previewTab")) {
    $("previewTab").addEventListener("click", switchToPreviewView);
}

if ($("codeTab")) {
    $("codeTab").addEventListener("click", switchToCodeView);
}

if ($("saveFile")) {
    $("saveFile").addEventListener("click", saveActiveFile);
}

if ($("saveProject")) {
    $("saveProject").addEventListener("click", saveProject);
}

if ($("newProject")) {
    $("newProject").addEventListener("click", newProject);
}

if ($("openProjects")) {
    $("openProjects").addEventListener("click", openSavedProjects);
}

if ($("addFile")) {
    $("addFile").addEventListener("click", addNewFile);
}

if ($("refreshPreview")) {
    $("refreshPreview").addEventListener("click", () => {
        renderPreview();
        showToast("Preview refreshed.");
    });
}

if ($("openPreview")) {
    $("openPreview").addEventListener("click", openPreviewInNewTab);
}

/* =========================================
   PUBLISH BUTTON
========================================= */

if ($("publishProject")) {
    $("publishProject").addEventListener("click", publishProject);
}

/* =========================================
   INITIALIZATION
========================================= */

updateProjectName();
renderFileTree();
updateBuildButton();
checkConnection();

console.log("NEXORA AI Builder initialized.");
