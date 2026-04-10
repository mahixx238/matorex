// static/script.js
// Global variables
let socket = null;
let currentChatUser = null;
let typingTimeout = null;
let pendingMedia = null;

// WebRTC variables
let peerConnection = null;
let localStream = null;
let currentCallType = null;
let callActive = false;

// DOM Elements
let messageInput, sendBtn, chatMessages, chatModal;

// Initialize Socket.IO
function initSocket() {
    socket = io();
    
    socket.on('connect', () => {
        console.log('Socket.IO connected');
        socket.emit('join');
    });
    
    // Receive a new message
    socket.on('new_message', (message) => {
        // If this message belongs to the currently open chat, append it immediately
        if (currentChatUser && currentChatUser.userId === message.from_user_id) {
            appendMessage(message, false);
            // Mark as read
            socket.emit('mark_read', { other_user_id: currentChatUser.userId });
        }
        // Update the friends list (so last message appears)
        if (typeof window.loadFriends === 'function') window.loadFriends();
        // Play notification sound
        playNotificationSound();
    });
    
    // Message sent confirmation (for sender)
    socket.on('message_sent', (message) => {
        if (currentChatUser && currentChatUser.userId === message.to_user_id) {
            // Already optimistically added
        }
        if (typeof window.loadFriends === 'function') window.loadFriends();
    });
    
    // Typing indicator
    socket.on('user_typing', (data) => {
        if (currentChatUser && currentChatUser.userId === data.sender_id) {
            const indicator = document.getElementById('typing-indicator');
            if (indicator) indicator.style.display = data.is_typing ? 'block' : 'none';
        }
    });
    
    // Messages seen by the other user
    socket.on('messages_read', (data) => {
        // Optional: update UI if needed
    });
    
    // WebRTC signaling events
    socket.on('incoming_call', (data) => {
        if (confirm(`${data.caller_username} is calling you (${data.call_type === 'video' ? 'Video' : 'Audio'}). Accept?`)) {
            acceptCall(data);
        } else {
            socket.emit('end_call', { target_user_id: data.caller_id });
        }
    });
    
    socket.on('call_answered', (data) => {
        if (peerConnection) {
            const answer = new RTCSessionDescription(data.signal_data);
            peerConnection.setRemoteDescription(answer);
        }
    });
    
    socket.on('ice_candidate', (data) => {
        if (peerConnection) {
            const candidate = new RTCIceCandidate(data.candidate);
            peerConnection.addIceCandidate(candidate);
        }
    });
    
    socket.on('call_ended', () => {
        endCall();
    });
}

// --------------------------------------------------------------
// Message rendering – handles text and media correctly
// --------------------------------------------------------------
function appendMessage(message, isSent) {
    const messagesDiv = document.getElementById('chat-messages');
    if (!messagesDiv) return;

    const messageDiv = document.createElement('div');
    messageDiv.className = `message ${isSent ? 'sent' : 'received'}`;

    let bubbleContent = '';
    if (message.content) {
        bubbleContent += `<div class="message-text">${escapeHtml(message.content)}</div>`;
    }
    if (message.media_url) {
        const url = message.media_url;
        if (url.match(/\.(jpeg|jpg|gif|png|webp)$/i)) {
            bubbleContent += `<img src="${url}" class="message-media" alt="image">`;
        } else if (url.match(/\.(mp4|webm|ogg)$/i)) {
            bubbleContent += `<video src="${url}" controls class="message-media"></video>`;
        } else if (url.match(/\.(mp3|wav|ogg)$/i)) {
            bubbleContent += `<audio src="${url}" controls class="message-media"></audio>`;
        } else {
            bubbleContent += `<a href="${url}" target="_blank" class="message-media">Download file</a>`;
        }
    }
    if (message.content || message.media_url) {
        bubbleContent += `<small class="message-time">${new Date(message.created_at).toLocaleTimeString()}</small>`;
        messageDiv.innerHTML = `<div class="message-bubble">${bubbleContent}</div>`;
        messagesDiv.appendChild(messageDiv);
        messagesDiv.scrollTop = messagesDiv.scrollHeight;
    }
}

// --------------------------------------------------------------
// Open chat modal – load messages and setup currentChatUser
// --------------------------------------------------------------
function openChatModal(userId, username, profilePic) {
    currentChatUser = { userId, username, profilePic };

    // Update modal header
    document.getElementById('chat-username').innerText = username;
    document.getElementById('chat-user-avatar').src = profilePic;
    document.getElementById('chatModalTitle').innerHTML = `
        <img src="${profilePic}" class="rounded-circle me-2" width="32" height="32">
        <span>${escapeHtml(username)}</span>
    `;

    const chatMessagesDiv = document.getElementById('chat-messages');
    chatMessagesDiv.innerHTML = '<div class="text-center p-3">Loading messages...</div>';

    // Fetch message history
    fetch(`/api/messages/${userId}`)
        .then(res => res.json())
        .then(messages => {
            chatMessagesDiv.innerHTML = '';
            messages.forEach(msg => {
                appendMessage(msg, msg.from_user_id === window.currentUserId);
            });
            chatMessagesDiv.scrollTop = chatMessagesDiv.scrollHeight;
        });

    const modal = new bootstrap.Modal(document.getElementById('chatModal'));
    modal.show();
}

// --------------------------------------------------------------
// Send message (text or media)
// --------------------------------------------------------------
function sendMessage() {
    if (!currentChatUser) return;
    const content = messageInput.value.trim();
    if (!content && !pendingMedia) return;

    const mediaUrl = pendingMedia || '';
    socket.emit('private_message', {
        receiver_id: currentChatUser.userId,
        content: content,
        media_url: mediaUrl
    });

    // Optimistic UI update
    const tempMessage = {
        id: Date.now(),
        from_user_id: window.currentUserId,
        to_user_id: currentChatUser.userId,
        content: content,
        media_url: mediaUrl,
        created_at: new Date().toISOString().replace('T', ' ').substring(0, 19),
        username: window.currentUsername,
        profile_pic: null
    };
    appendMessage(tempMessage, true);

    messageInput.value = '';
    pendingMedia = null;
}

// --------------------------------------------------------------
// Typing indicator
// --------------------------------------------------------------
function handleTyping() {
    if (!currentChatUser) return;
    if (typingTimeout) clearTimeout(typingTimeout);
    socket.emit('typing', { receiver_id: currentChatUser.userId, is_typing: true });
    typingTimeout = setTimeout(() => {
        socket.emit('typing', { receiver_id: currentChatUser.userId, is_typing: false });
    }, 1000);
}

// --------------------------------------------------------------
// Media upload
// --------------------------------------------------------------
function uploadMedia(file) {
    const formData = new FormData();
    formData.append('file', file);
    fetch('/api/upload-chat-media', {
        method: 'POST',
        body: formData
    }).then(res => res.json()).then(data => {
        if (data.success) {
            pendingMedia = data.url;
            sendMessage();
        } else {
            alert('Upload failed');
        }
    });
}

// --------------------------------------------------------------
// WebRTC Call Functions
// --------------------------------------------------------------
async function startCall(targetUserId, callType) {
    currentCallType = callType;
    try {
        localStream = await navigator.mediaDevices.getUserMedia({
            video: callType === 'video',
            audio: true
        });
        
        const localVideo = document.getElementById('local-video');
        if (localVideo) localVideo.srcObject = localStream;
        
        peerConnection = new RTCPeerConnection({
            iceServers: [{ urls: 'stun:stun.l.google.com:19302' }]
        });
        
        localStream.getTracks().forEach(track => {
            peerConnection.addTrack(track, localStream);
        });
        
        peerConnection.onicecandidate = (event) => {
            if (event.candidate) {
                socket.emit('ice_candidate', {
                    target_user_id: targetUserId,
                    candidate: event.candidate
                });
            }
        };
        
        peerConnection.ontrack = (event) => {
            const remoteVideo = document.getElementById('remote-video');
            if (remoteVideo) remoteVideo.srcObject = event.streams[0];
        };
        
        const offer = await peerConnection.createOffer();
        await peerConnection.setLocalDescription(offer);
        
        socket.emit('call_user', {
            target_user_id: targetUserId,
            signal_data: offer,
            call_type: callType
        });
        
        callActive = true;
        document.getElementById('callModalTitle').innerHTML = `Calling ${currentChatUser.username}...`;
        new bootstrap.Modal(document.getElementById('callModal')).show();
        
    } catch (err) {
        console.error('Error starting call:', err);
        alert('Cannot access camera/microphone');
    }
}

async function acceptCall(data) {
    currentCallType = data.call_type;
    try {
        localStream = await navigator.mediaDevices.getUserMedia({
            video: data.call_type === 'video',
            audio: true
        });
        
        const localVideo = document.getElementById('local-video');
        if (localVideo) localVideo.srcObject = localStream;
        
        peerConnection = new RTCPeerConnection({
            iceServers: [{ urls: 'stun:stun.l.google.com:19302' }]
        });
        
        localStream.getTracks().forEach(track => {
            peerConnection.addTrack(track, localStream);
        });
        
        peerConnection.onicecandidate = (event) => {
            if (event.candidate) {
                socket.emit('ice_candidate', {
                    target_user_id: data.caller_id,
                    candidate: event.candidate
                });
            }
        };
        
        peerConnection.ontrack = (event) => {
            const remoteVideo = document.getElementById('remote-video');
            if (remoteVideo) remoteVideo.srcObject = event.streams[0];
        };
        
        await peerConnection.setRemoteDescription(new RTCSessionDescription(data.signal_data));
        const answer = await peerConnection.createAnswer();
        await peerConnection.setLocalDescription(answer);
        
        socket.emit('answer_call', {
            caller_id: data.caller_id,
            signal_data: answer
        });
        
        callActive = true;
        document.getElementById('callModalTitle').innerHTML = `Call with ${data.caller_username}`;
        new bootstrap.Modal(document.getElementById('callModal')).show();
        
    } catch (err) {
        console.error('Error accepting call:', err);
    }
}

function endCall() {
    if (localStream) {
        localStream.getTracks().forEach(track => track.stop());
        localStream = null;
    }
    if (peerConnection) {
        peerConnection.close();
        peerConnection = null;
    }
    callActive = false;
    const modalEl = document.getElementById('callModal');
    if (modalEl) {
        const modal = bootstrap.Modal.getInstance(modalEl);
        if (modal) modal.hide();
    }
}

function toggleMute() {
    if (localStream) {
        const audioTrack = localStream.getAudioTracks()[0];
        if (audioTrack) {
            audioTrack.enabled = !audioTrack.enabled;
            const muteBtn = document.getElementById('toggle-mute-btn');
            if (muteBtn) {
                muteBtn.innerHTML = audioTrack.enabled ? '<i class="fas fa-microphone"></i> Mute' : '<i class="fas fa-microphone-slash"></i> Unmute';
            }
        }
    }
}

function toggleVideo() {
    if (localStream && currentCallType === 'video') {
        const videoTrack = localStream.getVideoTracks()[0];
        if (videoTrack) {
            videoTrack.enabled = !videoTrack.enabled;
            const videoBtn = document.getElementById('toggle-video-btn');
            if (videoBtn) {
                videoBtn.innerHTML = videoTrack.enabled ? '<i class="fas fa-video"></i> Video' : '<i class="fas fa-video-slash"></i> Video Off';
            }
        }
    }
}

// Helper functions
function escapeHtml(text) {
    if (!text) return '';
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

function playNotificationSound() {
    const audio = new Audio('https://www.soundjay.com/misc/sounds/bell-ringing-05.mp3');
    audio.volume = 0.3;
    audio.play().catch(e => console.log('Sound play failed'));
}

// --------------------------------------------------------------
// DOMContentLoaded event
// --------------------------------------------------------------
document.addEventListener('DOMContentLoaded', () => {
    initSocket();

    messageInput = document.getElementById('message-input');
    sendBtn = document.getElementById('send-message-btn');

    if (messageInput) {
        messageInput.addEventListener('input', handleTyping);
        messageInput.addEventListener('keypress', (e) => {
            if (e.key === 'Enter') sendMessage();
        });
    }
    if (sendBtn) sendBtn.addEventListener('click', sendMessage);

    const attachBtn = document.getElementById('attach-media-btn');
    const mediaInput = document.getElementById('media-file-input');
    if (attachBtn && mediaInput) {
        attachBtn.addEventListener('click', () => mediaInput.click());
        mediaInput.addEventListener('change', (e) => {
            if (e.target.files[0]) uploadMedia(e.target.files[0]);
            mediaInput.value = '';
        });
    }

    // Call buttons
    const videoCallBtn = document.getElementById('video-call-btn');
    const audioCallBtn = document.getElementById('audio-call-btn');
    if (videoCallBtn) {
        videoCallBtn.addEventListener('click', () => {
            if (currentChatUser) startCall(currentChatUser.userId, 'video');
        });
    }
    if (audioCallBtn) {
        audioCallBtn.addEventListener('click', () => {
            if (currentChatUser) startCall(currentChatUser.userId, 'audio');
        });
    }

    const endCallBtn = document.getElementById('end-call-btn');
    const muteBtn = document.getElementById('toggle-mute-btn');
    const videoToggleBtn = document.getElementById('toggle-video-btn');
    if (endCallBtn) {
        endCallBtn.addEventListener('click', () => {
            if (currentChatUser) socket.emit('end_call', { target_user_id: currentChatUser.userId });
            endCall();
        });
    }
    if (muteBtn) muteBtn.addEventListener('click', toggleMute);
    if (videoToggleBtn) videoToggleBtn.addEventListener('click', toggleVideo);

    // Expose openChatModal globally for friends.html and search.html
    window.openChatModal = openChatModal;
});

// --------------------------------------------------------------
// Login / Register page handlers (unchanged from original)
// --------------------------------------------------------------
if (document.getElementById('login-form')) {
    document.getElementById('login-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        const username = document.getElementById('username').value;
        const password = document.getElementById('password').value;
        const res = await fetch('/api/login', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({username, password})
        });
        const data = await res.json();
        if (data.success) window.location.href = data.redirect;
        else {
            const errDiv = document.getElementById('error-message');
            errDiv.textContent = data.error;
            errDiv.style.display = 'block';
        }
    });
}

if (document.getElementById('register-form')) {
    document.getElementById('register-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        const email = document.getElementById('email').value;
        const username = document.getElementById('username').value;
        const password = document.getElementById('password').value;
        const confirm_password = document.getElementById('confirm_password').value;
        const res = await fetch('/api/signup', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({email, username, password, confirm_password})
        });
        const data = await res.json();
        if (data.success) {
            new bootstrap.Modal(document.getElementById('verifyModal')).show();
        } else {
            const errDiv = document.getElementById('error-message');
            errDiv.textContent = data.error;
            errDiv.style.display = 'block';
        }
    });
    
    document.getElementById('verify-btn').addEventListener('click', async () => {
        const code = document.getElementById('verification-code').value;
        const res = await fetch('/api/verify', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({code})
        });
        const data = await res.json();
        if (data.success) window.location.href = data.redirect;
        else document.getElementById('verify-error').textContent = data.error;
    });
}

// Forgot password flow
if (document.getElementById('send-reset-code')) {
    document.getElementById('send-reset-code').addEventListener('click', async () => {
        const email = document.getElementById('reset-email').value;
        const res = await fetch('/api/forgot-password', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({email})
        });
        const data = await res.json();
        if (data.success) {
            document.getElementById('forgot-step-1').style.display = 'none';
            document.getElementById('forgot-step-2').style.display = 'block';
            document.getElementById('reset-message').innerHTML = '<div class="alert alert-success">Code sent!</div>';
        } else {
            document.getElementById('reset-message').innerHTML = `<div class="alert alert-danger">${data.error}</div>`;
        }
    });
    
    document.getElementById('verify-reset-code').addEventListener('click', async () => {
        const code = document.getElementById('reset-code').value;
        const res = await fetch('/api/verify-reset-code', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({code})
        });
        const data = await res.json();
        if (data.success) {
            document.getElementById('forgot-step-2').style.display = 'none';
            document.getElementById('forgot-step-3').style.display = 'block';
        } else {
            document.getElementById('reset-message').innerHTML = `<div class="alert alert-danger">${data.error}</div>`;
        }
    });
    
    document.getElementById('reset-password-btn').addEventListener('click', async () => {
        const newPassword = document.getElementById('new-password').value;
        const res = await fetch('/api/reset-password', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({new_password: newPassword})
        });
        const data = await res.json();
        if (data.success) {
            alert('Password reset successful! Please login.');
            window.location.href = '/login';
        } else {
            document.getElementById('reset-message').innerHTML = `<div class="alert alert-danger">${data.error}</div>`;
        }
    });
}