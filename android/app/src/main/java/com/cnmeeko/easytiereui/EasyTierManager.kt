package com.cnmeeko.easytiereui

import android.app.Activity
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.net.VpnService
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import androidx.core.app.NotificationCompat
import androidx.core.content.FileProvider
import java.io.File
import com.chaquo.python.Python
import com.chaquo.python.PyObject
import org.json.JSONArray
import org.json.JSONObject
import java.io.PrintWriter
import java.io.StringWriter

class EasyTierManager(
    private val context: Context,
    private var activity: Activity? = null,
) {
    companion object {
        private const val TAG = "EasyTierManager"
        const val VPN_REQUEST_CODE = 1001

        @Volatile
        private var cachedFacade: PyObject? = null

        fun getFacade(): PyObject? {
            cachedFacade?.let { return it }
            synchronized(this) {
                cachedFacade?.let { return it }
                val py = Python.getInstance()
                val mod = py.getModule("et_adapters.facade")
                cachedFacade = mod.callAttr("get_facade")
                return cachedFacade
            }
        }
    }

    private var currentInstanceNames: MutableList<String> = mutableListOf()
    private var pendingVpnParams: VpnParams? = null
    private val mainHandler = Handler(Looper.getMainLooper())

    @Volatile
    private var activeNetworkInstance: String? = null

    /** 停止所有网络期间为 true，用于拦截 Python 层逐实例 stop 时触发的中间态 VPN 重建。 */
    @Volatile
    private var stoppingAll = false

    /** 系统 VPN 授权框是否正在显示（避免自愈循环反复弹框）。 */
    @Volatile
    private var authDialogShowing = false

    /** 最近一次发起 VPN 服务启动的时间，用于避免刚建网卡时又被 onResume 重批。 */
    @Volatile
    private var lastVpnStartTs = 0L

    /** 界面在前台时轮询 Python 建 VPN 的循环是否在跑。 */
    @Volatile
    private var vpnPolling = false

    /** 用户在本进程内拒绝过 VPN 授权的时间点：短时间内不再反复弹授权框。 */
    @Volatile
    private var vpnAuthDeniedTs = 0L

    init {
        EasyTierVpnService.onRevokeCallback = {
            onVpnRevoked()
        }
    }

    fun bindActivity(activity: Activity) {
        AppLogger.info(TAG, "bindActivity")
        this.activity = activity
    }

    fun unbindActivity() {
        AppLogger.info(TAG, "unbindActivity")
        this.activity = null
        authDialogShowing = false
    }

    // ── Python 回调 ──────────────────────────────────────────

    fun startVpn(ipv4s: Array<String>, ipv6s: Array<String>, proxyCidrs: Array<String>, dnsServers: Array<String>, notificationTitle: String, notificationText: String, mtu: Int, instanceNames: Array<String>) {
        AppLogger.info(TAG, "startVpn: ipv4s=${ipv4s.contentToString()}, ipv6s=${ipv6s.contentToString()}, cidrs=${proxyCidrs.size}, dns=${dnsServers.size}, mtu=$mtu, instanceNames=${instanceNames.contentToString()}")
        if (stoppingAll) {
            AppLogger.info(TAG, "startVpn: ignored during stop-all, instanceNames=${instanceNames.contentToString()}")
            return
        }
        val names = instanceNames.toList()
        currentInstanceNames = names.toMutableList()
        activeNetworkInstance = names.firstOrNull()
        val params = VpnParams(names, ipv4s.toList(), ipv6s.toList(), proxyCidrs.toList(), dnsServers.toList(), notificationTitle, notificationText, mtu)
        // VpnService.prepare / startActivityForResult 必须在主线程执行，
        // 该回调来自 Python 监控线程，这里统一切回主线程。
        val needRebuild = EasyTierVpnService.instance != null
        if (needRebuild) {
            // 先彻底停掉旧服务，等 onDestroy 走完再起新的，
            // 否则新实例的 instance 会被旧实例的 onDestroy 清空，看起来像"VPN 没建"。
            stopVpnService()
            mainHandler.postDelayed({ doStartVpn(params) }, 400)
        } else {
            mainHandler.post { doStartVpn(params) }
        }
    }

    private fun doStartVpn(params: VpnParams) {
        try {
            currentInstanceNames = params.instanceNames.toMutableList()
            if (params.instanceNames.isNotEmpty()) {
                activeNetworkInstance = params.instanceNames.first()
            }
            val prepareIntent = VpnService.prepare(activity ?: context)
            if (prepareIntent != null) {
                val act = activity
                if (act != null) {
                    if (authDialogShowing) {
                        // 授权框还挂在那儿，别反复弹（自愈每 30s 会重试一次）
                        AppLogger.info(TAG, "startVpn: authorization dialog already showing, keep pending")
                        pendingVpnParams = params
                        return
                    }
                    AppLogger.info(TAG, "startVpn: VPN not authorized, showing dialog")
                    pendingVpnParams = params
                    authDialogShowing = true
                    act.startActivityForResult(prepareIntent, VPN_REQUEST_CODE)
                } else {
                    // 没有前台 Activity（例如从磁贴/后台启动）：先挂起，并提示用户打开应用授权，
                    // 授权完成后会自动重建 VPN；不能让组网只剩 Socks5 而没有 VPN。
                    AppLogger.warn(TAG, "startVpn: VPN not authorized and no Activity, keep pending and notify user")
                    pendingVpnParams = params
                    notifyNeedVpnAuth()
                }
                return
            }
            pendingVpnParams = null
            startVpnService(params)
        } catch (e: Exception) {
            val sw = StringWriter()
            e.printStackTrace(PrintWriter(sw))
            AppLogger.error(TAG, "doStartVpn error: ${sw}")
        }
    }

    /** VPN 虚拟网卡（tun）是否真的建立了。只看服务是否在是不够的：
     *  "启动配置中..."的前台服务也在，但它没有 tun，不能算 VPN 已建立。 */
    fun isVpnActive(): Boolean = EasyTierVpnService.isTunEstablished()

    /** 界面回到前台时调用：补 VPN 授权弹窗；组网在跑但 VPN 没建时立即让 Python 侧重批。 */
    fun onActivityResumed() {
        val act = activity ?: return
        val params = pendingVpnParams
        if (params != null) {
            try {
                val prepareIntent = VpnService.prepare(act)
                if (prepareIntent != null) {
                    AppLogger.info(TAG, "onActivityResumed: requesting pending VPN authorization")
                    authDialogShowing = true
                    act.startActivityForResult(prepareIntent, VPN_REQUEST_CODE)
                } else {
                    AppLogger.info(TAG, "onActivityResumed: VPN already authorized, starting pending VPN")
                    pendingVpnParams = null
                    startVpnService(params)
                }
            } catch (e: Exception) {
                AppLogger.error(TAG, "onActivityResumed failed: ${e.message}")
            }
        }
        // 授权可能是在系统设置里给的，也可能是上次被拒；回到前台统一让后端再同步一次。
        // 刚发起过建网卡（20 秒内）就不要再批一次，否则会把刚建好的 tun 打断。
        val sinceStart = System.currentTimeMillis() - lastVpnStartTs
        if (!isVpnActive() && sinceStart > 20000) {
            AppLogger.info(TAG, "onActivityResumed: VPN 未建立，请求后端重新建立")
            Thread {
                try {
                    if (isNetworkRunning()) {
                        getFacade()?.callAttr("resync_vpn")
                    }
                } catch (e: Exception) {
                    AppLogger.warn(TAG, "onActivityResumed: resync_vpn failed: ${e.message}")
                }
            }.start()
        }
        // 关键兜底：不管 Python→Kotlin 回调通不通，都由界面这边主动向 Python 要参数并建 VPN。
        // 否则一旦 jclass(MainActivity).getEasyTierManager() 取不到，就永远只有 Socks5、没有 tun。
        startVpnPolling()
    }

    /** 界面离开前台：停掉建 VPN 轮询（不停止已建立的 VPN）。 */
    fun onActivityPaused() {
        vpnPolling = false
        AppLogger.info(TAG, "onActivityPaused: vpn polling requested to stop, active=${isVpnActive()}")
    }

    /** 界面在前台期间，定期向 Python 询问「现在该建什么 VPN」，直到 tun 真正建立。 */
    private fun startVpnPolling() {
        if (isVpnActive()) {
            AppLogger.info(TAG, "startVpnPolling: VPN 已建立，无需轮询")
            return
        }
        if (vpnPolling) return
        vpnPolling = true
        Thread({
            AppLogger.info(TAG, "vpn polling started")
            var rounds = 0
            try {
                while (vpnPolling && !isVpnActive() && activity != null) {
                    rounds++
                    val deniedRecently = System.currentTimeMillis() - vpnAuthDeniedTs < 120000L
                    if (deniedRecently) {
                        if (rounds % 10 == 1) {
                            AppLogger.warn(TAG, "vpn polling: 用户刚拒绝过 VPN 授权，稍后再试")
                        }
                    } else {
                        val params = fetchVpnParamsFromPython()
                        if (params != null) {
                            AppLogger.info(
                                TAG,
                                "vpn polling: 拿到参数 ipv4=${params.ipv4s} instances=${params.instanceNames}，请求建 VPN"
                            )
                            mainHandler.post { doStartVpn(params) }
                            Thread.sleep(2500)
                        } else {
                            if (rounds % 8 == 1) {
                                AppLogger.info(TAG, "vpn polling: 暂无运行中的组网实例，继续等待")
                            }
                        }
                    }
                    Thread.sleep(1500)
                    if (rounds > 1200) {
                        AppLogger.warn(TAG, "vpn polling: 超过 1200 轮，退出本轮轮询")
                        break
                    }
                }
            } catch (e: Exception) {
                AppLogger.error(TAG, "vpn polling error: ${e.message}")
            } finally {
                vpnPolling = false
                AppLogger.info(TAG, "vpn polling stopped, active=${isVpnActive()}")
            }
        }, "vpn-poll").start()
    }

    /** 从 Python 侧拉取建 tun 参数（Kotlin→Python 方向，必通）。 */
    private fun fetchVpnParamsFromPython(): VpnParams? {
        return try {
            val facade = getFacade() ?: return null
            val raw = facade.callAttr("android_vpn_params_json").toString()
            if (raw.isNullOrBlank()) return null
            val obj = JSONObject(raw)
            val ipv4s = jsonArrayToList(obj.optJSONArray("ipv4"))
            if (ipv4s.isEmpty()) return null
            val names = jsonArrayToList(obj.optJSONArray("instances"))
            val params = VpnParams(
                names,
                ipv4s,
                jsonArrayToList(obj.optJSONArray("ipv6")),
                jsonArrayToList(obj.optJSONArray("routes")),
                jsonArrayToList(obj.optJSONArray("dns")),
                obj.optString("title", ""),
                obj.optString("text", ""),
                obj.optInt("mtu", 1400)
            )
            if (names.isNotEmpty()) {
                currentInstanceNames = names.toMutableList()
                if (activeNetworkInstance == null) {
                    activeNetworkInstance = names.firstOrNull()
                }
            }
            params
        } catch (e: Exception) {
            AppLogger.error(TAG, "fetchVpnParamsFromPython failed: ${e.message}")
            null
        }
    }

    private fun jsonArrayToList(arr: JSONArray?): List<String> {
        if (arr == null) return emptyList()
        val out = ArrayList<String>(arr.length())
        for (i in 0 until arr.length()) {
            val v = arr.optString(i, "")
            if (v.isNotEmpty()) out.add(v)
        }
        return out
    }

    private fun notifyNeedVpnAuth() {
        try {
            EasyTierVpnService.ensureNotificationChannel(context)
            val intent = Intent(context, MainActivity::class.java).apply {
                action = Intent.ACTION_MAIN
                addCategory(Intent.CATEGORY_LAUNCHER)
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
            }
            val pi = PendingIntent.getActivity(
                context, 3, intent,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
            )
            val notification = NotificationCompat.Builder(context, EasyTierVpnService.CHANNEL_ID)
                .setContentTitle("需要授权 VPN")
                .setContentText("点此打开应用并允许 VPN，手机才能接入组网")
                .setSmallIcon(R.drawable.ic_notification)
                .setContentIntent(pi)
                .setAutoCancel(true)
                .setPriority(NotificationCompat.PRIORITY_HIGH)
                .build()
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            nm.notify(3, notification)
            AppLogger.info(TAG, "notifyNeedVpnAuth: notification posted")
        } catch (e: Exception) {
            AppLogger.warn(TAG, "notifyNeedVpnAuth failed: ${e.message}")
        }
    }

    fun stopVpn(stopPythonNetwork: Boolean = false) {
        AppLogger.info(TAG, "stopVpn: stopPythonNetwork=$stopPythonNetwork, instances=$currentInstanceNames, active=$activeNetworkInstance")
        pendingVpnParams = null
        authDialogShowing = false
        val instances = currentInstanceNames.toList()
        stopVpnService()
        currentInstanceNames.clear()
        val active = activeNetworkInstance
        activeNetworkInstance = null
        if (stopPythonNetwork) {
            val targets = if (instances.isNotEmpty()) instances else listOfNotNull(active)
            stoppingAll = true
            try {
                for (target in targets) {
                    try {
                        getFacade()?.callAttr("stop_network", target)
                        AppLogger.info(TAG, "stopVpn: Python stop_network called for $target")
                    } catch (e: Exception) {
                        AppLogger.error(TAG, "stopVpn: stop_network failed for $target: ${e.message}")
                    }
                }
            } finally {
                stoppingAll = false
            }
        }
    }

    fun triggerAutoStart(): Boolean {
        AppLogger.info(TAG, "triggerAutoStart")
        try {
            val mod = Python.getInstance().getModule("actions.services")
            val result = mod.callAttr("start_all")
            val started = result != null && result.asList().isNotEmpty()
            AppLogger.info(TAG, "triggerAutoStart: result=$result, started=$started")
            return started
        } catch (e: Exception) {
            AppLogger.error(TAG, "triggerAutoStart failed: ${e.message}")
            return false
        }
    }

    /**
     * 统一的组网通知入口：由 Py 层各入口调用。
     * 若前台服务尚未创建则先创建（透传 title/text）；已创建则更新文案。
     * title/text 为 null 时使用默认的"启动配置中..."文案。
     */
    fun showNotification(instanceName: String, title: String? = null, text: String? = null) {
        AppLogger.info(TAG, "showNotification: $instanceName, serviceAlive=${EasyTierVpnService.instance != null}")
        activeNetworkInstance = instanceName
        val service = EasyTierVpnService.instance
        if (service == null) {
            EasyTierVpnService.postConnectingNotification(context, title, text)
        } else {
            service.updateNotification(title ?: EasyTierVpnService.defaultAppName(), text ?: EasyTierVpnService.defaultStartText())
        }
    }

    /**
     * 磁贴状态以「是否有组网配置运行中」为准，而非以 VPN 服务是否已建立为准。
     * 初始节点连不上时配置仍在运行（一直等待重试），磁贴也应显示为已开启。
     */
    fun isNetworkRunning(): Boolean {
        val names = currentInstanceNames.toList()
        if (names.isNotEmpty()) return names.any { safeStatus(it) }
        val instance = activeNetworkInstance ?: return false
        return safeStatus(instance)
    }

    private fun safeStatus(instance: String): Boolean {
        return try {
            val st = getFacade()?.callAttr("status", instance) ?: return false
            // Python bool 经 Chaquopy 转 String 为首字母大写 "True"/"False"，
            // 需大小写不敏感判断并兼容 "1"/"0"。
            when (st.toString().lowercase()) {
                "true", "1" -> true
                else -> false
            }
        } catch (e: Exception) {
            AppLogger.error(TAG, "safeStatus failed for $instance: ${e.message}")
            false
        }
    }

    // ── 授权回调 ─────────────────────────────────────────────

    fun onVpnAuthorizationResult(resultCode: Int) {
        authDialogShowing = false
        if (resultCode == Activity.RESULT_OK) {
            AppLogger.info(TAG, "VPN authorization granted")
            pendingVpnParams?.let {
                pendingVpnParams = null
                startVpnService(it)
            }
        } else {
            AppLogger.warn(TAG, "VPN authorization denied")
            vpnAuthDeniedTs = System.currentTimeMillis()
            pendingVpnParams = null
            EasyTierVpnService.notifyProblem(
                context,
                "未授权 VPN",
                "没有允许 VPN，手机无法接入组网（只能走 Socks5）。请在应用里重新开启组网并点“允许”。"
            )
        }
    }

    // ── VPN 控制 ─────────────────────────────────────────────

    private fun startVpnService(params: VpnParams) {
        try {
            activity?.let { act ->
                if (act.isFinishing) {
                    AppLogger.error(TAG, "Activity is finishing, cannot start VPN")
                    return
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.JELLY_BEAN_MR1 && act.isDestroyed) {
                    AppLogger.error(TAG, "Activity is destroyed, cannot start VPN")
                    return
                }
            }

            val intent = Intent(context, EasyTierVpnService::class.java)
            intent.putExtra("vpn_params", params)
            lastVpnStartTs = System.currentTimeMillis()

            AppLogger.info(TAG, "startVpnService: calling startService, instanceNames=${params.instanceNames}")
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }

            AppLogger.info(TAG, "VPN started: ${params.ipv4s}, CIDRs=${params.proxyCidrs.size}, DNS=${params.dnsServers.size}")
        } catch (e: Exception) {
            val sw = StringWriter()
            e.printStackTrace(PrintWriter(sw))
            AppLogger.error(TAG, "Start VPN error: ${sw}")
        }
    }

    private fun stopVpnService() {
        try {
            EasyTierVpnService.requestStop()
            AppLogger.info(TAG, "Called EasyTierVpnService.requestStop()")
            val intent = Intent(context, EasyTierVpnService::class.java)
            val stopped = context.stopService(intent)
            AppLogger.info(TAG, "stopService result=$stopped")
        } catch (e: Exception) {
            val sw = StringWriter()
            e.printStackTrace(PrintWriter(sw))
            AppLogger.error(TAG, "Stop VPN error: ${sw}")
        }
    }

    // ── 工具方法 ─────────────────────────────────────────────

    fun setLogLevel(level: String) {
        if (AppLogger.setLogLevel(level)) {
            AppLogger.info(TAG, "setLogLevel: changed to ${AppLogger.minLevel}")
        } else {
            AppLogger.warn(TAG, "setLogLevel: unknown level '$level'")
        }
    }

    fun getDeviceName(): String {
        try {
            val name = Settings.Global.getString(context.contentResolver, Settings.Global.DEVICE_NAME)
            if (!name.isNullOrEmpty()) {
                AppLogger.debug(TAG, "getDeviceName from Settings.Global: $name")
                return name
            }
        } catch (e: Exception) {
            AppLogger.debug(TAG, "getDeviceName from Settings.Global failed: ${e.message}")
        }
        try {
            val name = Settings.System.getString(context.contentResolver, "device_name")
            if (!name.isNullOrEmpty()) {
                AppLogger.debug(TAG, "getDeviceName from Settings.System: $name")
                return name
            }
        } catch (e: Exception) {
            AppLogger.debug(TAG, "getDeviceName from Settings.System failed: ${e.message}")
        }
        val model = Build.MODEL ?: "Unknown"
        AppLogger.debug(TAG, "getDeviceName fallback to Build.MODEL: $model")
        return model
    }

    fun installApk(filePath: String) {
        AppLogger.info(TAG, "installApk: $filePath")
        try {
            val apkFile = File(filePath)
            if (!apkFile.exists()) {
                AppLogger.error(TAG, "installApk: file not found: $filePath")
                return
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !context.packageManager.canRequestPackageInstalls()) {
                AppLogger.warn(TAG, "installApk: no REQUEST_INSTALL_PACKAGES permission, opening settings")
                val intent = Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES).apply {
                    data = Uri.parse("package:${context.packageName}")
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                context.startActivity(intent)
                return
            }
            val intent = Intent(Intent.ACTION_VIEW).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                    val uri = FileProvider.getUriForFile(
                        context,
                        "${context.packageName}.fileprovider",
                        apkFile
                    )
                    setDataAndType(uri, "application/vnd.android.package-archive")
                } else {
                    val uri = Uri.fromFile(apkFile)
                    setDataAndType(uri, "application/vnd.android.package-archive")
                }
            }
            context.startActivity(intent)
            AppLogger.info(TAG, "installApk: intent started")
        } catch (e: Exception) {
            AppLogger.error(TAG, "installApk: failed", e)
        }
    }

    private fun onVpnRevoked() {
        AppLogger.info(TAG, "onVpnRevoked: VPN was revoked by another app")
        val instances = currentInstanceNames.toList()
        currentInstanceNames.clear()
        if (instances.isNotEmpty()) {
            Thread {
                for (instanceName in instances) {
                    try {
                        AppLogger.info(TAG, "onVpnRevoked: stopping Python network instance $instanceName")
                        val facade = getFacade()
                        if (facade != null) {
                            facade.callAttr("stop_network", instanceName)
                            AppLogger.info(TAG, "onVpnRevoked: Python network instance stopped")
                        }
                    } catch (e: Exception) {
                        AppLogger.error(TAG, "onVpnRevoked: stop_network failed for $instanceName: ${e.message}")
                    }
                }
            }.start()
        }
    }
}