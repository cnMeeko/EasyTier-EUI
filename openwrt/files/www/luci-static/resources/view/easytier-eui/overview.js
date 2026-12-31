'use strict';
'require view';
'require uci';

/* LuCI 菜单入口：把 EasyTier-EUI 面板「嵌」在 LuCI 右侧内容区里，不跳出 OpenWrt 后台。
 * 面板端口取自 /etc/config/easytier-eui 的 main.port，默认 15666。
 * 面板本身不发 X-Frame-Options / CSP，因此可以正常被 iframe 内嵌。 */
return view.extend({
	load: function () {
		return uci.load('easytier-eui').then(function () {
			return uci.get('easytier-eui', 'main', 'port') || '15666';
		}).catch(function () {
			return '15666';
		});
	},

	render: function (port) {
		var base = window.location.protocol + '//' + window.location.hostname + ':' + port + '/';

		/* LuCI 内容区默认带内边距，这里用负边距让 iframe 铺满右侧 */
		return E('div', { style: 'margin:-16px -16px 0 -16px' }, [
			E('iframe', {
				src: base,
				frameborder: '0',
				style: 'display:block;width:100%;height:calc(100vh - 96px);min-height:600px;border:0;background:#fff'
			}),
			E('div', { style: 'padding:4px 16px;text-align:right;font-size:12px;opacity:.7' }, [
				E('a', { href: base, target: '_blank', rel: 'noopener' }, _('在新窗口打开面板'))
			])
		]);
	},

	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
