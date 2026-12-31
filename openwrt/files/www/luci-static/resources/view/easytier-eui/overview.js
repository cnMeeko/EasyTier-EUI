'use strict';
'require view';
'require uci';

/* LuCI 菜单入口：直接跳转到 EasyTier-EUI 自带的面板
 * 端口取自 /etc/config/easytier-eui 的 main.port，默认 15666 */
return view.extend({
	load: function () {
		return uci.load('easytier-eui').then(function () {
			var port = uci.get('easytier-eui', 'main', 'port') || '15666';
			var url = window.location.protocol + '//' + window.location.hostname + ':' + port + '/';
			window.location.replace(url);
		}).catch(function () {
			window.location.replace(window.location.protocol + '//' + window.location.hostname + ':15666/');
		});
	},

	render: function () {
		return E('div', { 'class': 'cbi-page-actions' }, [
			E('p', {}, _('正在跳转到 EasyTier-EUI 面板…'))
		]);
	}
});
