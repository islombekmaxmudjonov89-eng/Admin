
const API = "";

const loginScreen = document.getElementById("loginScreen");
const dashboard = document.getElementById("dashboard");
const loginForm = document.getElementById("loginForm");
const loginError = document.getElementById("loginError");
const passwordInput = document.getElementById("password");

const uploadForm = document.getElementById("uploadForm");
const gameName = document.getElementById("gameName");
const gameFiles = document.getElementById("gameFiles");
const fileNames = document.getElementById("fileNames");
const uploadMessage = document.getElementById("uploadMessage");
const buildBtn = document.getElementById("buildBtn");

const gamesList = document.getElementById("gamesList");
const totalProjects = document.getElementById("totalProjects");
const runningProjects = document.getElementById("runningProjects");

const dropZone = document.getElementById("dropZone");


// =========================================================
// API
// =========================================================

async function api(path, options = {}) {
    const response = await fetch(API + path, {
        credentials: "same-origin",
        ...options
    });

    let data = {};

    try {
        data = await response.json();
    } catch {
        data = {};
    }

    if (response.status === 401) {
        showLogin();
        throw new Error(data.detail || "Please log in again.");
    }

    if (!response.ok) {
        throw new Error(data.detail || "Request failed.");
    }

    return data;
}


// =========================================================
// AUTHENTICATION UI
// =========================================================

function showDashboard() {
    loginScreen.classList.add("hidden");
    dashboard.classList.remove("hidden");

    loadGames();
}

function showLogin() {
    dashboard.classList.add("hidden");
    loginScreen.classList.remove("hidden");
}


// =========================================================
// LOGIN
// =========================================================

loginForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    loginError.textContent = "";

    const password = passwordInput.value;

    if (!password) {
        loginError.textContent = "Please enter your password.";
        return;
    }

    const body = new URLSearchParams();
    body.set("password", password);

    const submitButton = loginForm.querySelector(
        'button[type="submit"]'
    );

    if (submitButton) {
        submitButton.disabled = true;
    }

    try {
        await api("/api/login", {
            method: "POST",
            headers: {
                "Content-Type": "application/x-www-form-urlencoded"
            },
            body: body.toString()
        });

        passwordInput.value = "";
        showDashboard();

    } catch (error) {
        loginError.textContent = error.message;

    } finally {
        if (submitButton) {
            submitButton.disabled = false;
        }
    }
});


// =========================================================
// LOGOUT
// =========================================================

document.getElementById("logoutBtn").addEventListener(
    "click",
    async () => {
        try {
            await api("/api/logout", {
                method: "POST"
            });
        } catch (error) {
            console.error(error);
        }

        showLogin();
    }
);


// =========================================================
// REFRESH
// =========================================================

document.getElementById("refreshBtn").addEventListener(
    "click",
    loadGames
);


// =========================================================
// FILE SELECTION
// =========================================================

gameFiles.addEventListener("change", () => {
    const files = Array.from(gameFiles.files || []);

    fileNames.textContent = files.length
        ? files.map(file => file.name).join(", ")
        : "No files selected";
});


// =========================================================
// DRAG AND DROP
// =========================================================

dropZone.addEventListener("dragover", (event) => {
    event.preventDefault();
    dropZone.classList.add("dragging");
});

dropZone.addEventListener("dragleave", () => {
    dropZone.classList.remove("dragging");
});

dropZone.addEventListener("drop", (event) => {
    event.preventDefault();

    dropZone.classList.remove("dragging");

    if (event.dataTransfer.files.length) {
        gameFiles.files = event.dataTransfer.files;
        gameFiles.dispatchEvent(new Event("change"));
    }
});


// =========================================================
// UPLOAD PROJECT
// =========================================================

uploadForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const files = Array.from(gameFiles.files || []);

    if (!files.length) {
        uploadMessage.textContent = "Please select your game files.";
        return;
    }

    const formData = new FormData();

    formData.append("name", gameName.value.trim());

    files.forEach(file => {
        formData.append("files", file, file.name);
    });

    buildBtn.disabled = true;
    buildBtn.textContent = "BUILDING...";

    uploadMessage.textContent =
        "Uploading and preparing your game...";

    try {
        const result = await api("/api/projects", {
            method: "POST",
            body: formData
        });

        uploadMessage.textContent =
            "Game created successfully!";

        uploadForm.reset();
        fileNames.textContent = "No files selected";

        await loadGames();

        if (result.play_url) {
            window.open(
                result.play_url,
                "_blank",
                "noopener"
            );
        }

    } catch (error) {
        uploadMessage.textContent = error.message;

    } finally {
        buildBtn.disabled = false;
        buildBtn.innerHTML = 'BUILD &amp; RUN <span>→</span>';
    }
});


// =========================================================
// PROJECT LIST
// =========================================================

async function loadGames() {
    gamesList.innerHTML =
        '<p class="muted">Loading projects...</p>';

    try {
        const result = await api("/api/projects");

        const projects = result.projects || [];

        totalProjects.textContent = projects.length;

        runningProjects.textContent = projects.filter(
            project => project.running
        ).length;

        if (!projects.length) {
            gamesList.innerHTML =
                '<p class="muted">No games uploaded yet.</p>';
            return;
        }

        gamesList.innerHTML = "";

        for (const project of projects) {
            const item = document.createElement("div");
            item.className = "game-item";

            // Project information
            const info = document.createElement("div");
            info.className = "game-info";

            const title = document.createElement("h3");
            title.textContent = project.name;

            const detail = document.createElement("p");

            detail.textContent =
                `ID: ${project.id} · ${
                    project.running ? "RUNNING" : "STOPPED"
                }`;

            info.append(title, detail);

            // Actions
            const actions = document.createElement("div");
            actions.className = "game-actions";

            // PLAY link
            const openLink = document.createElement("a");

            openLink.className = "small-btn run";
            openLink.textContent = "PLAY ↗";
            openLink.href = project.play_url;
            openLink.target = "_blank";
            openLink.rel = "noopener";

            if (!project.running) {
                openLink.style.display = "none";
            }

            // START button
            const startButton = document.createElement("button");

            startButton.className = "small-btn run";
            startButton.textContent = "START";
            startButton.disabled = project.running;

            startButton.addEventListener("click", () => {
                startProject(project.id);
            });

            // STOP button
            const stopButton = document.createElement("button");

            stopButton.className = "small-btn stop";
            stopButton.textContent = "STOP";
            stopButton.disabled = !project.running;

            stopButton.addEventListener("click", () => {
                stopProject(project.id);
            });

            // DELETE button
            const deleteButton = document.createElement("button");

            deleteButton.className = "small-btn stop";
            deleteButton.textContent = "DELETE";

            deleteButton.addEventListener("click", () => {
                deleteProject(project.id, project.name);
            });

            actions.append(
                openLink,
                startButton,
                stopButton,
                deleteButton
            );

            item.append(info, actions);

            gamesList.appendChild(item);
        }

    } catch (error) {
        gamesList.textContent = error.message;
    }
}


// =========================================================
// START PROJECT
// =========================================================

async function startProject(id) {
    try {
        const result = await api(
            `/api/projects/${encodeURIComponent(id)}/start`,
            {
                method: "POST"
            }
        );

        await loadGames();

        if (result.play_url) {
            window.open(
                result.play_url,
                "_blank",
                "noopener"
            );
        }

    } catch (error) {
        alert(error.message);
    }
}


// =========================================================
// STOP PROJECT
// =========================================================

async function stopProject(id) {
    try {
        await api(
            `/api/projects/${encodeURIComponent(id)}/stop`,
            {
                method: "POST"
            }
        );

        await loadGames();

    } catch (error) {
        alert(error.message);
    }
}


// =========================================================
// DELETE PROJECT
// =========================================================

async function deleteProject(id, name) {
    const confirmed = confirm(
        `Are you sure you want to delete "${name}"?`
    );

    if (!confirmed) {
        return;
    }

    try {
        await api(
            `/api/projects/${encodeURIComponent(id)}`,
            {
                method: "DELETE"
            }
        );

        await loadGames();

    } catch (error) {
        alert(error.message);
    }
}


// =========================================================
// SESSION CHECK
// =========================================================

async function checkSession() {
    try {
        const result = await api("/api/me");

        if (result.authenticated) {
            showDashboard();
        } else {
            showLogin();
        }

    } catch {
        showLogin();
    }
}


// =========================================================
// INITIALIZE
// =========================================================

checkSession();
