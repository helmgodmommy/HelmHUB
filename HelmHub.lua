-- HelmHub | Minimal Game Loader v2.4
local LOADER_VERSION = "2.4"
if not game:IsLoaded() then
    pcall(function() game.Loaded:Wait() end)
end

local Players = game:GetService("Players")
if not Players.LocalPlayer then
    pcall(function() Players:GetPropertyChangedSignal("LocalPlayer"):Wait() end)
end

local ReplicatedStorage = game:GetService("ReplicatedStorage")
local StarterGui = game:GetService("StarterGui")
local env = (typeof(getgenv) == "function" and getgenv()) or _G
if env and env.__HelmHubLoadingJob == game.JobId and (env.__HelmAIRunning == true or (os.clock() - (env.__HelmHubLoadingAt or 0)) < 15) then
    return
end
if env then
    env.__HelmHubLoadingJob = game.JobId
    env.__HelmHubLoadingAt = os.clock()
end

local GITHUB_BASE = "https://raw.githubusercontent.com/helmgodmommy/HelmHUB/main/"
local LOCAL_BASE = "http://127.0.0.1:8000/"
local placeId = game.PlaceId
local gameId = game.GameId

-- Chỉ đăng ký đúng các game đang hỗ trợ (khớp nghiêm ngặt PlaceId / GameId / Signature)
local Games = {
    {
        Name = "Anime Champions X",
        Path = "games/AnimeChampionsX.lua",
        AltPaths = { "obfuscator/games/AnimeChampionsX.lua" },
        PlaceIds = { [78266264678775] = true, [79755351995296] = true },
        UniverseIds = { [10778033190] = true },
        Check = function()
            local net = ReplicatedStorage:FindFirstChild("Network")
            local cfg = ReplicatedStorage:FindFirstChild("Config")
            return (net ~= nil and (net:FindFirstChild("EngagePack") ~= nil or net:FindFirstChild("PullFromBanner") ~= nil))
                or (cfg ~= nil and cfg:FindFirstChild("Champions") ~= nil and cfg:FindFirstChild("Quests") ~= nil)
        end
    },
    {
        Name = "Anime Dimensions",
        Path = "games/AnimeDimensions.lua",
        AltPaths = { "obfuscator/games/AnimeDimensions.lua" },
        PlaceIds = {
            [6938803436] = true, [6990129309] = true, [6990133340] = true,
            [6990131029] = true, [7338881230] = true, [7274690025] = true
        },
        UniverseIds = { [2655311011] = true, [2712497672] = true },
        Check = function()
            local rf = ReplicatedStorage:FindFirstChild("RemoteFunctions")
            local re = ReplicatedStorage:FindFirstChild("RemoteEvents")
            return rf ~= nil and rf:FindFirstChild("MainRemoteFunction") ~= nil
                and re ~= nil and re:FindFirstChild("MainRemoteEvent") ~= nil
        end
    },
    {
        Name = "Anime Incursions",
        Path = "games/AnimeIncursions.lua",
        AltPaths = { "obfuscator/games/AnimeIncursions.lua" },
        PlaceIds = {
            [98761131900777] = true,
            [75538150505228] = true,
            [115064673448500] = true,
            [71732073312122] = true,
            [82880906748524] = true,
            [88028701957615] = true,
            [90131672664037] = true
        },
        UniverseIds = { [10788632072] = true },
        Check = function()
            local lui = ReplicatedStorage:FindFirstChild("LobbyUI")
            local st = ReplicatedStorage:FindFirstChild("Stages")
            local wd = ReplicatedStorage:FindFirstChild("WaveDefense")
            return (lui ~= nil and lui:FindFirstChild("Remotes") ~= nil)
                and ((st ~= nil and st:FindFirstChild("Remotes") ~= nil) or (wd ~= nil and wd:FindFirstChild("Remotes") ~= nil))
        end
    }
}

local function DetectGame()
    for _, g in ipairs(Games) do
        if g.PlaceIds[placeId] or g.UniverseIds[gameId] then
            return g
        end
    end
    for _, g in ipairs(Games) do
        local ok, hit = pcall(g.Check)
        if ok and hit then return g end
    end
    return nil
end

local function CleanLua(raw)
    if type(raw) ~= "string" or #raw < 80 then return nil end
    if raw:sub(1, 3) == "\239\187\191" then raw = raw:sub(4) end
    local head = raw:sub(1, 120):gsub("^%s+", ""):lower()
    local c1 = head:sub(1, 1)
    if c1 == "" or c1 == "<" or c1 == "{" or head:find("404: not found", 1, true) then
        return nil
    end
    return raw
end

local function FetchScript(gameCfg)
    local isDev = (_G.DevMode == true) or (env and env.DevMode == true)
    local paths = { gameCfg.Path }
    for _, p in ipairs(gameCfg.AltPaths or {}) do paths[#paths + 1] = p end

    if isDev then
        for _, p in ipairs(paths) do
            local ok, body = pcall(game.HttpGet, game, LOCAL_BASE .. p .. "?t=" .. tostring(os.clock()))
            local src = ok and CleanLua(body)
            if src then
                local fn, err = loadstring(src)
                if fn then return fn else warn("[HelmHub] loadstring error:", err) end
            end
        end
    end

    if typeof(isfile) == "function" and typeof(readfile) == "function" then
        for _, p in ipairs(paths) do
            local okEx, ex = pcall(isfile, p)
            if okEx and ex then
                local okRd, body = pcall(readfile, p)
                local src = okRd and CleanLua(body)
                if src then
                    local fn, err = loadstring(src)
                    if fn then return fn else warn("[HelmHub] loadstring error:", err) end
                end
            end
        end
    end

    for _, p in ipairs(paths) do
        local ok, body = pcall(game.HttpGet, game, GITHUB_BASE .. p .. "?t=" .. tostring(math.floor(os.time() / 60)))
        local src = ok and CleanLua(body)
        if src then
            local fn, err = loadstring(src)
            if fn then return fn else warn("[HelmHub] loadstring error:", err) end
        end
    end
    return nil
end

local target = DetectGame()
if not target then
    pcall(function()
        StarterGui:SetCore("SendNotification", {
            Title = "HelmHub v" .. LOADER_VERSION,
            Text = "Game chưa hỗ trợ (PlaceId: " .. tostring(placeId) .. ")",
            Duration = 5
        })
    end)
    return
end

_G.HelmGameName = target.Name
if env then
    env.HelmGameName = target.Name
end

-- Tự chạy lại HelmHub khi chuyển server / vào trận (chỉ xếp hàng 1 lần)
local qot = (typeof(queue_on_teleport) == "function" and queue_on_teleport)
    or (typeof(queueonteleport) == "function" and queueonteleport)
    or (type(syn) == "table" and typeof(syn.queue_on_teleport) == "function" and syn.queue_on_teleport)
    or (typeof(fluxus) == "table" and typeof(fluxus.queue_on_teleport) == "function" and fluxus.queue_on_teleport)
    or nil
if qot and env and env.__HelmTeleportQueueArmed ~= true then
    local devFlag = ((_G.DevMode == true) or (env.DevMode == true)) and "true" or "false"
    local hidFlag = ((_G.StartHidden == true) or (env.HelmStartHidden == true)) and "true" or "false"
    local qPayload = string.format([[
task.spawn(function()
    if not game:IsLoaded() then pcall(function() game.Loaded:Wait() end) end
    local p = game:GetService("Players")
    while not p.LocalPlayer do task.wait(0.1) end
    task.wait(2.5)
    local e = (typeof(getgenv) == "function" and getgenv()) or _G
    if e and e.__HelmDisableAutoReload == true then return end
    if e and (e.__HelmAIRunning == true or e.__HelmHubLoadingJob == game.JobId) then
        if e.__HelmAILoadJob == game.JobId or e.__HelmHubLoadingJob == game.JobId then
            return
        end
    end
    _G.DevMode = %s
    _G.StartHidden = %s
    local s = nil
    if _G.DevMode and type(isfile) == "function" and type(readfile) == "function" then
        local okEx, ex = pcall(isfile, "HelmHub.lua")
        if okEx and ex then pcall(function() s = readfile("HelmHub.lua") end) end
    end
    if _G.DevMode and (type(s) ~= "string" or #s < 80) then
        pcall(function() s = game:HttpGet("%sHelmHub.lua?t=" .. tostring(os.clock())) end)
    end
    if type(s) ~= "string" or #s < 80 then
        pcall(function() s = game:HttpGet("%sHelmHub.lua?t=" .. tostring(math.floor(os.time() / 60))) end)
    end
    if type(s) == "string" and #s > 80 then
        local fn = loadstring(s)
        if fn then pcall(fn) end
    end
end)
]], devFlag, hidFlag, LOCAL_BASE, GITHUB_BASE)
    local okQ = pcall(qot, qPayload)
    if okQ then
        env.__HelmTeleportQueueArmed = true
        env.__HelmLaunchedByLoader = true
    end
end

local runFn = FetchScript(target)
if not runFn then
    warn("[HelmHub] Không thể tải script cho: " .. tostring(target.Name))
    return
end

local ok, err = pcall(runFn)
if not ok then
    warn("[HelmHub] Lỗi chạy " .. tostring(target.Name) .. ":", err)
end
