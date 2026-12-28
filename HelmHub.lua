-- HelmHub | Minimal Game Loader v3.0
local LOADER_VERSION = "3.0"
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
local placeId = game.PlaceId
local gameId = game.GameId
local curJobId = tostring(game.JobId or "")
local jobKey = tostring(placeId) .. ":" .. curJobId

local function IsPlaceAlreadyActive()
    if not env then return false end
    if env.__HelmHubActiveJob == jobKey then
        return true
    end
    if env.__HelmHubLoadingJob == jobKey and (os.clock() - (tonumber(env.__HelmHubLoadingAt) or 0)) < 30 then
        return true
    end
    if env.__HelmACXActive == true then
        return true
    end
    if env.__HelmADBootingJob == jobKey and (os.clock() - (tonumber(env.__HelmADBootingAt) or 0)) < 15 then
        return true
    end
    if env.__HelmADActive == true and env.__HelmADBootPlaceId == placeId and tostring(env.__HelmADBootJobId or "") == curJobId then
        return true
    end
    if env.__HelmAIRunning == true and tostring(env.__HelmAILoadJob or "") == curJobId then
        return true
    end
    if env.__HelmUTDXActive == true then
        return true
    end
    return false
end

if IsPlaceAlreadyActive() then
    return
end

env.__HelmHubLoadingJob = jobKey
env.__HelmHubLoadingAt = os.clock()
env.HelmHubBootId = tostring(os.clock()) .. "_" .. tostring(math.random(1000, 9999))

local function ClearLoadingLock()
    if env and env.__HelmHubLoadingJob == jobKey then
        env.__HelmHubLoadingJob = nil
        env.__HelmHubLoadingAt = nil
    end
end

local GITHUB_BASE = "https://raw.githubusercontent.com/helmgodmommy/HelmHUB/main/"
local LOCAL_BASE = "http://127.0.0.1:8000/"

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
            [98761131900777] = true
        },
        UniverseIds = { [10788632072] = true },
        Check = function()
            local lui = ReplicatedStorage:FindFirstChild("LobbyUI")
            local st = ReplicatedStorage:FindFirstChild("Stages")
            local wd = ReplicatedStorage:FindFirstChild("WaveDefense")
            return (lui ~= nil and lui:FindFirstChild("Remotes") ~= nil)
                and ((st ~= nil and st:FindFirstChild("Remotes") ~= nil) or (wd ~= nil and wd:FindFirstChild("Remotes") ~= nil))
        end
    },
    {
        Name = "Universal Tower Defense X",
        Path = "games/UniversalTowerDefenseX.lua",
        AltPaths = { "obfuscator/games/UniversalTowerDefenseX.lua" },
        PlaceIds = {
            [133410800847665] = true,
            [106402284955512] = true
        },
        UniverseIds = { [7488190691] = true },
        Check = function()
            return ReplicatedStorage:FindFirstChild("BytenetStorage") ~= nil
                and ReplicatedStorage:FindFirstChild("Packages") ~= nil
                and ReplicatedStorage:FindFirstChild("Shared") ~= nil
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

local function TryCompile(body)
    local src = CleanLua(body)
    if not src then return nil end
    local fn, err = loadstring(src)
    if fn then return fn end
    warn("[HelmHub] loadstring error:", err)
    return nil
end

local function FetchScript(gameCfg)
    local isDev = (_G.DevMode == true) or (env and env.DevMode == true)
    local paths = { gameCfg.Path }
    for _, p in ipairs(gameCfg.AltPaths or {}) do paths[#paths + 1] = p end

    if isDev then
        for _, p in ipairs(paths) do
            local ok, body = pcall(game.HttpGet, game, LOCAL_BASE .. p .. "?t=" .. tostring(os.clock()))
            local fn = ok and TryCompile(body)
            if fn then return fn end
        end
    end

    if typeof(isfile) == "function" and typeof(readfile) == "function" then
        for _, p in ipairs(paths) do
            local okEx, ex = pcall(isfile, p)
            if okEx and ex then
                local okRd, body = pcall(readfile, p)
                local fn = okRd and TryCompile(body)
                if fn then return fn end
            end
        end
    end

    local cacheBust = tostring(math.floor(os.time() / 60))
    for _, p in ipairs(paths) do
        local ok, body = pcall(game.HttpGet, game, GITHUB_BASE .. p .. "?t=" .. cacheBust)
        local fn = ok and TryCompile(body)
        if fn then return fn end
    end
    return nil
end

local target = DetectGame()
if not target then
    ClearLoadingLock()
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
    if e then
        if e.__HelmDisableAutoReload == true then return end
        local jid = tostring(game.JobId or "")
        local jkey = tostring(game.PlaceId) .. ":" .. jid
        if e.__HelmHubActiveJob == jkey
            or e.__HelmHubLoadingJob == jkey
            or e.__HelmADBootingJob == jkey
            or e.__HelmACXActive == true
            or (e.__HelmADActive == true and tostring(e.__HelmADBootJobId or "") == jid)
            or (e.__HelmAIRunning == true and tostring(e.__HelmAILoadJob or "") == jid)
            or e.__HelmUTDXActive == true then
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
    ClearLoadingLock()
    warn("[HelmHub] Không thể tải script cho: " .. tostring(target.Name))
    return
end

local ok, err = pcall(runFn)
ClearLoadingLock()
if not ok then
    warn("[HelmHub] Lỗi chạy " .. tostring(target.Name) .. ":", err)
    return
end
if env then
    env.__HelmHubActiveJob = jobKey
end
