// Point d'entree de la micro-VM DSH (#313). Root sert seulement a ouvrir la socket du relais,
// montee par l'hote ; la commande recue en argument tourne sans privilege (uid 1000).
const net = require('net')
const { spawn } = require('child_process')

const server = net.createServer(client => {
  const relay = net.connect('/run/relay.sock')
  client.pipe(relay).pipe(client)
  client.on('error', () => relay.destroy())
  relay.on('error', () => client.destroy())
})
server.on('error', error => { console.error('relais: ' + error.code); process.exit(70) })
server.listen(8900, '127.0.0.1', () => {
  const child = spawn('setpriv', ['--reuid', '1000', '--regid', '1000', '--clear-groups', '--no-new-privs',
    '--', ...process.argv.slice(2)], { stdio: 'inherit' })
  child.on('error', error => { console.error('setpriv: ' + error.code); process.exit(71) })
  child.on('exit', (code, signal) => process.exit(signal ? 72 : code))
})
